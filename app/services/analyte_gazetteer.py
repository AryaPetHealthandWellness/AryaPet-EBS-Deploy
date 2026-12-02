"""Canonicalizes lab analyte names so the same measurement from two labs lines up.

Labs spell the same analyte differently - "ALP", "Alk Phos", "Alkaline Phosphatase",
"S. Alkaline Phosphatase" are one thing. Without normalization a pet's trend for that
analyte silently splits into several unrelated series.

This is a spaCy PhraseMatcher over a hand-maintained alias table rather than a UMLS/
LOINC linker: those are built for human medicine and the linker's knowledge base alone
needs about a gigabyte, where this covers the analytes that actually appear on companion
-animal panels in a few kilobytes. Unknown analytes pass through with their original
name rather than being dropped - an unmapped result is still a result worth storing.
"""

from functools import lru_cache
from typing import Any

# canonical name -> aliases (lowercased; the canonical name itself is matched too).
# Covers the standard companion-animal chemistry, haematology and electrolyte panels.
ANALYTE_ALIASES: dict[str, tuple[str, ...]] = {
    # ── Liver ──
    "Alanine Aminotransferase": ("alt", "sgpt", "alt (sgpt)", "s. alt", "serum alt"),
    "Aspartate Aminotransferase": ("ast", "sgot", "ast (sgot)", "s. ast"),
    "Alkaline Phosphatase": ("alp", "alk phos", "alkaline phosphate", "s. alkaline phosphatase", "sap"),
    "Gamma-Glutamyl Transferase": ("ggt", "gamma gt", "g.g.t"),
    "Total Bilirubin": ("total bilirubin", "bilirubin total", "t. bilirubin", "tbil"),
    "Direct Bilirubin": ("direct bilirubin", "bilirubin direct", "conjugated bilirubin", "dbil"),
    "Indirect Bilirubin": ("indirect bilirubin", "bilirubin indirect", "unconjugated bilirubin"),
    "Albumin": ("albumin", "s. albumin", "alb"),
    "Globulin": ("globulin", "s. globulin", "glob"),
    "Total Protein": ("total protein", "protein total", "t. protein", "tp"),
    "Albumin/Globulin Ratio": ("a/g ratio", "ag ratio", "albumin globulin ratio", "a:g ratio"),
    # ── Kidney ──
    "Creatinine": ("creatinine", "s. creatinine", "creat", "serum creatinine"),
    "Blood Urea": ("blood urea", "urea", "s. urea", "serum urea"),
    "Blood Urea Nitrogen": ("bun", "blood urea nitrogen", "urea nitrogen"),
    "BUN/Creatinine Ratio": ("bun/creatinine ratio", "bun creatinine ratio", "b/c ratio"),
    "Uric Acid": ("uric acid", "s. uric acid"),
    "Symmetric Dimethylarginine": ("sdma", "symmetric dimethylarginine"),
    # ── Electrolytes & minerals ──
    "Sodium": ("sodium", "na", "na+", "s. sodium"),
    "Potassium": ("potassium", "k", "k+", "s. potassium"),
    "Chloride": ("chloride", "cl", "cl-", "s. chloride"),
    "Calcium": ("calcium", "ca", "total calcium", "s. calcium"),
    "Phosphorus": ("phosphorus", "phosphate", "inorganic phosphorus", "po4", "p"),
    "Magnesium": ("magnesium", "mg", "s. magnesium"),
    # ── Metabolic ──
    "Glucose": ("glucose", "blood glucose", "random blood sugar", "rbs", "fasting blood sugar", "fbs"),
    "Cholesterol": ("cholesterol", "total cholesterol", "s. cholesterol"),
    "Triglycerides": ("triglycerides", "tg", "s. triglycerides"),
    "Amylase": ("amylase", "s. amylase"),
    "Lipase": ("lipase", "s. lipase"),
    # ── Haematology ──
    "Haemoglobin": ("haemoglobin", "hemoglobin", "hb", "hgb"),
    "Packed Cell Volume": ("pcv", "packed cell volume", "haematocrit", "hematocrit", "hct"),
    "Red Blood Cell Count": ("rbc", "red blood cell count", "rbc count", "erythrocyte count"),
    "White Blood Cell Count": ("wbc", "white blood cell count", "wbc count", "tlc", "total leucocyte count"),
    "Platelet Count": ("platelet count", "platelets", "plt", "thrombocyte count"),
    "Neutrophils": ("neutrophils", "neutrophil", "polymorphs", "segmented neutrophils"),
    "Lymphocytes": ("lymphocytes", "lymphocyte", "lymph"),
    "Monocytes": ("monocytes", "monocyte", "mono"),
    "Eosinophils": ("eosinophils", "eosinophil", "eos"),
    "Basophils": ("basophils", "basophil", "baso"),
    "Mean Corpuscular Volume": ("mcv", "mean corpuscular volume"),
    "Mean Corpuscular Haemoglobin": ("mch", "mean corpuscular hemoglobin", "mean corpuscular haemoglobin"),
    "Mean Corpuscular Haemoglobin Concentration": ("mchc", "mean corpuscular hemoglobin concentration"),
    "Red Cell Distribution Width": ("rdw", "rdw-cv", "red cell distribution width"),
    "Reticulocyte Haemoglobin": ("retic-hgb", "retic hgb", "reticulocyte haemoglobin",
                                 "reticulocyte hemoglobin", "chr", "ret-he"),
    "Plateletcrit": ("pct", "plateletcrit", "thrombocrit"),
    "Platelet Distribution Width": ("pdw", "platelet distribution width"),
    "Reticulocytes": ("retic", "reticulocytes", "reticulocyte", "reticulocyte count"),
    "Nucleated Red Blood Cells": ("nrbc", "nucleated rbc", "nucleated red blood cells"),
    "Band Neutrophils": ("bands", "band neutrophils", "band cells", "band forms"),
    "Large Unstained Cells": ("luc", "large unstained cells"),
    "Mean Platelet Volume": ("mpv", "mean platelet volume"),
    "Total Protein (refractometer)": ("tp-ref", "tp ref", "total solids", "total protein refractometer"),
    "Plasma Protein": ("plasma protein", "plasma proteins"),
    "Fibrinogen": ("fibrinogen", "plasma fibrinogen"),
    "Myeloid:Erythroid Ratio": ("m:e", "m:e ratio", "myeloid erythroid ratio"),
    # ── Other chemistry ──
    "Bicarbonate": ("bicarbonate", "hco3", "bicarb"),
    "Anion Gap": ("anion gap",),
    "Creatine Kinase": ("ck", "cpk", "creatine kinase", "creatine phosphokinase"),
    "Lactate Dehydrogenase": ("ldh", "lactate dehydrogenase"),
    "Glutamate Dehydrogenase": ("gldh", "glutamate dehydrogenase"),
    "Sorbitol Dehydrogenase": ("sdh", "sorbitol dehydrogenase"),
    "Iron": ("iron", "serum iron", "s. iron"),
    "Total Iron Binding Capacity": ("tibc", "total iron binding capacity"),
    "Transferrin Saturation": ("%sat", "transferrin saturation", "tsat", "iron saturation"),
    "Fructosamine": ("fructosamine", "s. fructosamine"),
    "Beta-Hydroxybutyrate": ("bhb", "beta hydroxybutyrate", "beta-hydroxybutyrate", "3-hydroxybutyrate"),
    "Non-Esterified Fatty Acids": ("nefa", "non-esterified fatty acids", "free fatty acids"),
    "C-Reactive Protein": ("crp", "c-reactive protein", "c reactive protein"),
    "Lactate": ("lactate", "lactic acid", "lac", "blood lactate"),
    "Ammonia": ("ammonia", "nh3", "blood ammonia"),
    "Total CO2": ("total co2", "tco2", "carbon dioxide", "co2"),
    "Sodium/Potassium Ratio": ("na/k ratio", "na:k ratio", "sodium potassium ratio",
                               "sodium/potassium ratio"),
    "Osmolality (calculated)": ("osmolality", "calculated osmolality", "osmolality (calculated)"),
    "Phenobarbital": ("phenobarbital", "phenobarbitone", "phenobarbital level"),
    "Potassium Bromide": ("potassium bromide", "kbr", "bromide"),
    # ── Pancreas & gut ──
    "Trypsin-Like Immunoreactivity": ("tli", "ctli", "ftli", "trypsin-like immunoreactivity",
                                      "trypsin like immunoreactivity"),
    "Pancreatic Lipase Immunoreactivity": ("spec cpl", "spec fpl", "cpl", "fpl", "cpli", "fpli", "pli",
                                           "pancreatic lipase", "pancreatic lipase immunoreactivity",
                                           "canine pancreatic lipase", "feline pancreatic lipase"),
    "Cobalamin": ("cobalamin", "vitamin b12", "vit b12", "b12", "serum cobalamin"),
    "Folate": ("folate", "folic acid", "vitamin b9", "serum folate"),
    "Bile Acids (fasting)": ("fasting bile acids", "pre-prandial bile acids", "preprandial bile acids",
                             "bile acids pre", "pre bile acids", "sba pre", "bile acids fasting"),
    "Bile Acids (post-meal)": ("post-prandial bile acids", "postprandial bile acids", "bile acids post",
                               "post bile acids", "sba post", "2 hr post bile acids", "bile acids post meal"),
    # ── Kidney & urine ──
    "Urine Protein:Creatinine Ratio": ("upc", "up:uc", "upcr", "upc ratio", "urine protein creatinine ratio",
                                       "urine protein:creatinine ratio", "protein:creatinine ratio",
                                       "protein creatinine ratio", "urine p/c ratio"),
    "Urine Specific Gravity": ("usg", "specific gravity", "sp gravity", "sp. gravity", "sp gr",
                               "urine specific gravity", "urine sg"),
    "Urine Glucose": ("urine glucose", "glucose (urine)", "urine sugar"),
    "Urine Protein": ("urine protein", "protein (urine)", "urine albumin"),
    "Urine Bilirubin": ("urine bilirubin", "bilirubin (urine)"),
    "Urine Ketones": ("urine ketones", "ketones", "ketone", "ketone bodies", "ketones (urine)"),
    "Urine Blood": ("urine blood", "blood (urine)", "occult blood", "urine occult blood"),
    # ── Clotting ──
    "Prothrombin Time": ("pt", "prothrombin time", "one-stage prothrombin time", "ospt"),
    "Activated Partial Thromboplastin Time": ("aptt", "ptt", "activated partial thromboplastin time",
                                              "partial thromboplastin time"),
    "Thrombin Clotting Time": ("tct", "thrombin clotting time", "thrombin time"),
    "D-Dimer": ("d-dimer", "d dimer", "ddimer"),
    "Antithrombin": ("antithrombin", "antithrombin iii", "at iii", "atiii"),
    "Protein C": ("protein c", "protein c activity"),
    # ── Blood gas (plain "pH" is left out: on a urine report it means urine pH) ──
    "Blood pH": ("blood ph", "venous ph", "arterial ph"),
    "pCO2": ("pco2", "pco₂", "partial pressure of carbon dioxide"),
    "pO2": ("po2", "po₂", "partial pressure of oxygen"),
    # ── Heart ──
    "NT-proBNP": ("nt-probnp", "ntprobnp", "nt probnp", "probnp", "cardiopet probnp"),
    "Cardiac Troponin": ("troponin", "troponin i", "ctni", "hs-ctni", "cardiac troponin",
                         "cardiac troponin i"),
    # ── Immunology ──
    "Immunoglobulin G": ("igg", "immunoglobulin g"),
    "Immunoglobulin M": ("igm", "immunoglobulin m"),
    "Immunoglobulin A": ("iga", "immunoglobulin a"),
    "Alpha-1 Globulin": ("alpha 1", "alpha-1", "alpha 1 globulin", "alpha-1 globulin", "total a1"),
    "Alpha-2 Globulin": ("alpha 2", "alpha-2", "alpha 2 globulin", "alpha-2 globulin", "total a2"),
    "Total Alpha Globulin": ("total alpha", "total alpha globulin", "total a"),
    "Beta-1 Globulin": ("beta 1", "beta-1", "beta 1 globulin", "beta-1 globulin", "total b1"),
    "Beta-2 Globulin": ("beta 2", "beta-2", "beta 2 globulin", "beta-2 globulin", "total b2"),
    "Total Beta Globulin": ("total beta", "total beta globulin", "total b"),
    "Gamma Globulin": ("gamma", "gamma globulin", "gamma globulins"),
    # ── Infection tests (positive / negative) ──
    "Heartworm Antigen": ("heartworm", "heartworm antigen", "heartworm ag", "dirofilaria",
                          "dirofilaria immitis", "hw ag", "chw"),
    "Ehrlichia Antibody": ("ehrlichia", "ehrlichia canis", "e. canis", "ehrlichia antibody", "ehrlichiosis"),
    "Anaplasma Antibody": ("anaplasma", "anaplasma antibody", "anaplasma phagocytophilum",
                           "anaplasma platys"),
    "Lyme Disease Antibody": ("lyme", "lyme disease", "borrelia", "borrelia burgdorferi", "lyme antibody"),
    "Canine Parvovirus Antigen": ("parvo", "parvovirus", "cpv", "canine parvovirus", "parvovirus antigen",
                                  "cpv ag", "cpv antigen"),
    "Canine Distemper Antigen": ("distemper", "cdv", "canine distemper", "cdv ag", "distemper antigen"),
    "Babesia": ("babesia", "babesia gibsoni", "babesia canis", "babesiosis"),
    "Leptospira": ("leptospira", "leptospirosis", "lepto"),
    "Giardia Antigen": ("giardia", "giardia antigen"),
    "FeLV Antigen": ("felv", "felv antigen", "feline leukemia virus", "feline leukaemia virus"),
    "FIV Antibody": ("fiv", "fiv antibody", "feline immunodeficiency virus"),
    # ── Endocrine ──
    "Adrenocorticotropic Hormone": ("acth", "endogenous acth", "adrenocorticotropic hormone"),
    "Insulin": ("insulin", "serum insulin"),
    "Thyroxine": ("t4", "thyroxine", "total t4", "tt4", "thyroxine (t4)", "total thyroxine"),
    "Free Thyroxine": ("free t4", "ft4", "free thyroxine"),
    "Thyroid Stimulating Hormone": ("tsh", "ctsh", "canine tsh", "thyroid stimulating hormone"),
    "Cortisol": ("cortisol", "s. cortisol"),
}


def _normalize_key(text: str) -> str:
    """Strips the punctuation and spacing that varies between labs so 'Alk. Phos'
    and 'alk phos' land on the same lookup key."""
    cleaned = "".join(c if (c.isalnum() or c in "/") else " " for c in text.lower())
    return " ".join(cleaned.split())


@lru_cache(maxsize=1)
def _lookup() -> dict[str, str]:
    table: dict[str, str] = {}
    for canonical, aliases in ANALYTE_ALIASES.items():
        table[_normalize_key(canonical)] = canonical
        for alias in aliases:
            table[_normalize_key(alias)] = canonical
    return table


def canonical_analyte(name: str) -> str | None:
    """Canonical name for an analyte label, or None if it isn't one we know."""
    if not name or not name.strip():
        return None
    return _lookup().get(_normalize_key(name))


def annotate_parameters(parameters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adds `canonical_name` to each parameter that maps to a known analyte, leaving
    the lab's own wording in `name` untouched so nothing is lost in translation."""
    for parameter in parameters:
        canonical = canonical_analyte(parameter.get("name", ""))
        if canonical:
            parameter["canonical_name"] = canonical
    return parameters
