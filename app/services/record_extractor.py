"""Builds a pet record shaped like the app's Add Document form from a document's text
(and, for PDFs, its table geometry).

One output field per form field, in form order:

  document_type        one of DOCUMENT_TYPES, or None when the evidence is absent or
                       split between types (abstain rather than guess)
  visit_date           ISO date of the visit / test result, or None
  document_title       the document's own heading(s), or None
  clinic_provider      the issuing clinic / lab as printed, or None
  tags                 subset of UI_TAGS, each backed by wording in the document body
  primary_diagnosis    the clinician's own wording, or None
  parameters           every measured value: table rows plus "Name = value unit" lines
  results_notes        remarks/interpretation printed with the results, or None
  symptoms             complaint items, excluding negated ones ("No emesis")
  medications          drug_name / dosage / frequency, frequency left None when unstated
  clinical_notes       observations and remaining notes, or None
  clinical_directives  follow-up instructions

followed by fields the form doesn't have yet:

  vaccinations         vaccine / date_given / batch / next_due, as printed
  procedures           procedures performed (surgery, dressing, imaging study ...)

Everything is copied from the source text, not inferred: no normal ranges are supplied,
no frequency is defaulted, and no diagnosis is derived from values. Missing fields stay
None / []. This is deterministic rule-based extraction (no spaCy), so the same document
always produces the same record.

`type` and `sections` are also emitted in the previous card's shape so the current app
keeps rendering lab tables until it reads the fields above.
"""

import re
from datetime import date
from typing import Any

from app.services.analyte_gazetteer import annotate_parameters
from app.services.csv_report import read_spreadsheet_report
from app.services.pdf_table_extractor import extract_lab_sections_from_pdf, extract_pdf_text
from app.services.result_rows import is_header_line, is_panel_title, sections_from_lines

DOCUMENT_TYPES = ("vet_visit", "lab_report", "surgery", "vaccination", "prescription", "other")
UI_TAGS = (
    "Wellness",
    "Dental",
    "Surgery",
    "Bloodwork",
    "Vaccines",
    "Routine",
    "Preventive Care",
    "Emergency",
)

# ── Line hygiene ────────────────────────────────────────────────────────────

# Printed disclaimers, footers and signature lines. Matching against them would tag a
# record from "SPECIFIC TREATMENT OF OTHER PETS" or a lab's legal small print.
_BOILERPLATE_RE = re.compile(
    r"please (note|contact|call)|powered by|generated on|authori[sz]ed signature|"
    r"page \d+ of \d+|end of report|results depend on|only an aid|medico|"
    r"inter ?laboratory|correlated with the clinical|^_{3,}|^[*\s]+$",
    re.IGNORECASE,
)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.strip()]


def _is_boilerplate(line: str) -> bool:
    if _BOILERPLATE_RE.search(line):
        return True
    # Long all-capitals lines are notices, not clinical content.
    letters = [c for c in line if c.isalpha()]
    return len(line) > 40 and bool(letters) and all(c.isupper() for c in letters)


# ── Labelled sections ("Complaint ...", "Diagnosis: ...") ─────────────────

_SECTION_LABELS: dict[str, str] = {
    "complaint": r"(?:chief |presenting )?complaints?|reason for visit|presenting signs|c/o|"
    r"(?:clinical |case )?history|h\s*/\s*o",
    # Pathology (histopathology / cytology) labels. Their printed name is kept with the
    # text - "Stifle joint." means nothing in the notes without "Location of sample".
    "pathology": r"location of (?:the )?(?:sample|specimen|lesion)|(?:sample|specimen|biopsy) "
    r"(?:site|location)|site of (?:sample|biopsy|lesion)|nature of (?:sample|specimen)|"
    r"(?:gross|microscopic|macroscopic) (?:description|findings|examination)|grading|grade",
    "observations": r"observations?|clinical findings|findings|physical exam(?:ination)?|"
    r"examination|vitals|study|views?|technique",
    "diagnosis": r"(?:provisional |tentative |final |differential |histopatholog\w* |"
    r"cytolog\w* |morphologic(?:al)? )?diagnosis|assessment|impression|"
    r"pathologist'?s? (?:interpretation|opinion|comments?)|conclusion",
    "notes": r"notes|plan|treatment(?: plan)?|advice|adv|recommendations?|instructions",
    "medications": r"rx|prescription|medications?|medicines|drugs prescribed",
    "results_notes": r"remarks?|comments?|interpretation",
    "procedures": r"procedures?(?: performed| done)?|surgery (?:performed|done)|surgical procedure|"
    r"operation(?: performed)?",
}
_LABEL_RES = {
    key: re.compile(rf"^(?:{pattern})\b\s*(?P<sep>[:\-–]\s*)?(?P<rest>.*)$", re.IGNORECASE)
    for key, pattern in _SECTION_LABELS.items()
}
# A block ends at these even when no new label follows.
_BLOCK_END_RE = re.compile(r"^(next visit|authori[sz]ed|end of report|\*{3,}|_{3,})", re.IGNORECASE)
# "Next visit on: 21.10.2025" is itself a follow-up instruction, not just a block end.
_FOLLOW_UP_LINE_RE = re.compile(r"^(?:next (?:visit|review|vaccination)|follow[- ]?up)\b", re.IGNORECASE)
# Patient/header fields ("Patient: Simba", "Date: 15/06/2026", "Clinic: ..."). When a
# document's text runs bottom-up they follow "Diagnosis:" directly and would otherwise
# be read as more of the diagnosis.
_HEADER_FIELD_RE = re.compile(
    r"^(?:patient|pet|owner|parent|name|date|clinic|hospital|doctor|dr|vet|veterinarian|consultant|"
    r"breed|species|age|sex|gender|lab id|ref(?:erred)? by|patient id|pet id)\b(?: name)?\s*[:\-]",
    re.IGNORECASE,
)


_TREATMENT_HEADING_RE = re.compile(
    r"^(?:treatment|medication)s?\s+(?:sheet|chart|record|history|summary|administration)\b", re.IGNORECASE
)


def _section_label(line: str) -> tuple[str, str, str] | None:
    """(section, printed label, text after the label) when the line opens a labelled
    section.

    The label must be followed by a separator or by a capitalised word, so prose like
    "Treatment of the wound was..." isn't mistaken for a "Treatment" heading."""
    # "Treatment Sheet History" names the document; it doesn't open a notes block.
    if _TREATMENT_HEADING_RE.match(line):
        return None
    for key, regex in _LABEL_RES.items():
        m = regex.match(line)
        if m is None:
            continue
        rest = m.group("rest").strip()
        if key == "medications" and rest and not m.group("sep"):
            # "Medication A - 5 mg" is a prescription row, not a heading whose
            # content happens to begin with a capital letter.
            continue
        if m.group("sep") or not rest or rest[0].isupper():
            label = line[: m.start("sep") if m.group("sep") else m.start("rest")].strip()
            return key, label, rest
    return None


def _labelled_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        label = _section_label(line)
        if label is not None:
            current, printed, rest = label
            sections.setdefault(current, [])
            if current == "pathology":
                # One entry per label; wrapped lines are appended to it below.
                sections[current].append(f"{printed.capitalize()}: {rest}".rstrip())
            elif rest:
                sections[current].append(rest)
            continue
        follow_up = _FOLLOW_UP_LINE_RE.match(line)
        if follow_up:
            # Skip blank print-outs ("Next Visit on: ______") - nothing was written in.
            filled_in = re.sub(r"^\s*(?:on|date|in)?\s*[:\-]?", "", line[follow_up.end() :])
            if re.search(r"[A-Za-z0-9]", filled_in):
                sections.setdefault("follow_up", []).append(line)
                current = None
            elif re.search(r"_{3,}", line):
                current = None
            else:
                sections.setdefault("follow_up", []).append(line)
                current = "follow_up"
            continue
        if _BLOCK_END_RE.match(line) or _is_boilerplate(line) or _HEADER_FIELD_RE.match(line):
            current = None
            continue
        if _TITLE_RE.search(line) and len(line.split()) <= 6:
            # A report heading ("VETERINARY CLINIC REPORT") is never section content.
            current = None
            continue
        if current == "follow_up":
            sections[current][-1] = f"{sections[current][-1]} {line}"
        elif current == "pathology":
            # Pathology prose is wrapped across lines; keep it as one paragraph.
            sections[current][-1] = f"{sections[current][-1]} {line}"
        elif current is not None:
            sections[current].append(line)
    return sections


# ── Dates ───────────────────────────────────────────────────────────────────

_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for m in names
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_RES = (
    # 21.09.2025 / 21/09/2025 / 21-09-25 - read day first, as Indian clinics print them.
    re.compile(r"\b(?P<d>\d{1,2})[./-](?P<m>\d{1,2})[./-](?P<y>\d{4}|\d{2})\b"),
    # 2025-09-21
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b"),
    # 16 Dec, 2022 / 16th December 2022
    re.compile(
        rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<mon>{_MONTH_NAMES})\.?,?\s+(?P<y>\d{{4}})\b", re.I
    ),
    # December 16, 2022
    re.compile(
        rf"\b(?P<mon>{_MONTH_NAMES})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{4}})\b", re.I
    ),
)
# Most to least specific. "Generated on" is last: it's when the PDF was printed.
_DATE_LABELS = (
    r"visit date|date of visit|consultation date",
    r"date of (?:test )?result|result date|report(?:ed)? date|date of report|test (?:time|date)",
    r"(?:sample|specimen) (?:received|collected|collection) date|collection date|"
    r"date of collection|(?:sample|specimen) (?:received|collected)(?: on)?",
    r"\bdate\b",
    r"generated on",
)


def _parse_date(text: str) -> str | None:
    for regex in _DATE_RES:
        m = regex.search(text)
        if m is None:
            continue
        groups = m.groupdict()
        try:
            month = _MONTHS[groups["mon"].lower()] if groups.get("mon") else int(groups["m"])
            year = int(groups["y"])
            if year < 100:
                year += 2000
            day = int(groups["d"])
            if not groups.get("mon") and month > 12 and day <= 12:
                # "08/18/2022" can only be month first (US systems such as ShelterLuv).
                day, month = month, day
            return date(year, month, day).isoformat()
        except (ValueError, KeyError):
            continue
    return None


def _find_date(text: str) -> str | None:
    for label in _DATE_LABELS:
        for m in re.finditer(rf"(?:{label})\s*[:\-]?\s*", text, re.IGNORECASE):
            # Only the text right after the label, so "Date:" doesn't borrow a date
            # printed further along the line.
            parsed = _parse_date(text[m.end() : m.end() + 25])
            if parsed:
                return parsed
    return None


# ── Header fields ──────────────────────────────────────────────────────────

_PROVIDER_RE = re.compile(
    r"\b(clinic|hospital|diagnostics?|laborator(?:y|ies)|labs?|pet care|animal care|"
    r"vet(?:erinary)? (?:centre|center|care)|foundation|shelter|rescue|spca|humane society|"
    r"animal welfare|sanctuary)\b",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r"\b(clinical notes|consultation (?:notes|record|summary)|case sheet|discharge summary|"
    r"prescription|vaccination (?:certificate|record|card)|immuni[sz]ation record|"
    r"operative report|surgery report|surgical report|anaest?hesia record|"
    r"radiology report|x-?ray report|ultrasound report|lab(?:oratory)? report|test report|invoice|"
    r"clinic(?:al)? report|visit report|histopatholog\w*|cytolog(?:y|ical) (?:report|examination)|"
    r"biopsy report|fnac report|treatment (?:sheet|chart|record|summary)(?: history)?|"
    r"treatment history|medication (?:administration )?(?:record|chart|sheet))\b",
    re.IGNORECASE,
)
_PROVIDER_LABEL_RE = re.compile(
    r"^(?:clinic|hospital|lab(?:oratory)?|provider|cent(?:re|er)|issued by)\s*(?:name)?\s*[:\-]\s*",
    re.IGNORECASE,
)


def _find_provider(lines: list[str]) -> str | None:
    # Letterhead sits at the top; a clinic named in the body is usually a referral.
    for line in lines[:10]:
        if "@" in line or "www." in line.lower() or _is_boilerplate(line):
            continue
        labelled = _PROVIDER_LABEL_RE.match(line)
        if labelled:
            return line[labelled.end() :].strip() or None
        # Patient fields ("LAB ID :") and the report's own heading ("SYNTHETIC
        # VETERINARY LAB REPORT") name no provider, even when they say "lab".
        if _HEADER_FIELD_RE.match(line) or re.search(r"\b(?:name|age|breed|species)\s*:", line, re.I):
            continue
        if _TITLE_RE.search(line):
            continue
        if _PROVIDER_RE.search(line):
            return line
    # Labs whose letterhead is an image often name themselves only in their printed
    # conditions ("Neither DiagnoPet, nor its employees ...").
    for line in lines:
        m = _SELF_NAMING_RE.search(line)
        if m:
            return (m.group("name") or m.group("name2")).strip(" ,.")
    return None


_SELF_NAMING_RE = re.compile(
    r"\b(?i:neither) (?P<name>[A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3}),? nor (?:its|their)\b|"
    r"\b(?i:thank you for choosing) (?P<name2>[A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*){0,3})"
)


# Headings naming a kind of document beyond _TITLE_RE's fixed phrases ("Abdominal
# Ultrasonography", "Stool Examination", "SNAP 4Dx Plus Test", "Dental Chart").
_KIND_WORD_RE = re.compile(
    r"\b(report|test|profile|panel|examination|analysis|summary|certificate|chart|record|card|"
    r"notes|count|biochemistry|ha?ematology|urinalysis|ultrasonograph\w*|ultrasound|sonograph\w*|"
    r"echocardiograph\w*|radiograph\w*|x-?ray|scan|ecg|histopatholog\w*|cytolog\w*|biopsy|"
    r"prescription|invoice)\b",
    re.IGNORECASE,
)
# Headings that say what kind of document it is but nothing about this one - every
# visit would otherwise be titled "Clinical Notes".
_GENERIC_TITLE_RE = re.compile(
    r"^(?:clinical notes|consultation(?: notes| record| summary)?|case sheet|"
    r"(?:veterinary )?clinic(?:al)? report|visit report|lab(?:oratory)? report|test report|"
    r"prescription|rx)$",
    re.IGNORECASE,
)
# Kept in capitals when an all-capitals heading is re-cased.
_ACRONYMS = {
    "CBC", "LFT", "KFT", "RFT", "ALT", "AST", "ALP", "BUN", "ECG", "EKG", "MRI", "CT", "PCR",
    "ELISA", "SNAP", "FNAC", "CRP", "TSH", "T3", "T4", "FT4", "USG", "UTI", "DNA", "RBC", "WBC",
}
_SMALL_WORDS = {"of", "and", "&", "for", "the", "in", "on", "with", "to"}
_TITLE_TYPE_NAMES = {
    "vet_visit": "Consultation",
    "lab_report": "Lab Report",
    "prescription": "Prescription",
    "vaccination": "Vaccination Record",
    "surgery": "Surgery Report",
}


def _heading_case(line: str) -> str:
    """An all-capitals heading in Title Case with its abbreviations intact ("CBC",
    "SNAP 4Dx"); anything else is kept as printed, bar abbreviations an earlier step
    already re-cased ("Cbc")."""
    letters = [c for c in line if c.isalpha()]
    if not letters or not all(c.isupper() for c in letters):
        return " ".join(
            w.upper() if w.strip("(),.:;").upper() in _ACRONYMS else w for w in line.split()
        )

    def word(w: str, first: bool) -> str:
        core = w.strip("(),.:;")
        if core.upper() in _ACRONYMS or any(c.isdigit() for c in core):
            return w
        if not first and core.lower() in _SMALL_WORDS:
            return w.lower()
        return "-".join(part[:1].upper() + part[1:].lower() for part in w.split("-"))

    return " ".join(word(w, i == 0) for i, w in enumerate(line.split()))


def _is_letterhead(line: str) -> bool:
    """A clinic or lab name, even one ending in "Laboratory Report"."""
    rest = _TITLE_RE.sub("", line)
    return bool(_PROVIDER_RE.search(rest)) and len(rest.split()) >= 2


def _printed_heading(lines: list[str]) -> str | None:
    """The document's own heading near the top, as printed."""
    for line in lines[:15]:
        if _is_boilerplate(line) or _HEADER_FIELD_RE.match(line) or _is_letterhead(line):
            continue
        if ":" in line or not (1 <= len(line.split()) <= 8) or _section_label(line):
            continue
        # Table column headings ("Test Description Value(s) Unit(s) Reference Range").
        if is_header_line(line):
            continue
        if _TITLE_RE.search(line) or _KIND_WORD_RE.search(line) or is_panel_title(line):
            return line.strip(" :-")
    # A heading sharing its line with a field ("Clinical Notes Date: 16 Dec, 2022").
    for line in lines[:15]:
        m = _TITLE_RE.search(line)
        if m and not _is_boilerplate(line) and not _is_letterhead(line):
            return m.group(1)
    return None


def _join_panels(titles: list[str]) -> str:
    """"Liver Function Test" + "Kidney Function Test" -> "Liver & Kidney Function Tests"."""
    if len(titles) == 1:
        return titles[0]
    words = [t.split() for t in titles]
    shared = 0
    while all(len(w) > shared + 1 for w in words) and len({w[-1 - shared].lower() for w in words}) == 1:
        shared += 1
    if shared:
        heads = [" ".join(w[:-shared]) for w in words]
        tail = " ".join(words[0][-shared:])
        tail = tail if tail.endswith("s") else tail + "s"
        return f"{', '.join(heads[:-1])} & {heads[-1]} {tail}"
    return f"{', '.join(titles[:-1])} & {titles[-1]}"


def _subject(diagnosis: str | None) -> str | None:
    """The gist of a diagnosis for a title: "Hematoma due to allergic reaction..." ->
    "Hematoma"."""
    if not diagnosis:
        return None
    gist = re.split(r"\s+(?:due to|secondary to|caused by|because of|with)\b|\s+-\s+|[,;.(]", diagnosis)[0]
    words = gist.split()
    return " ".join(words[:6]) if words else None


def _find_title(
    lines: list[str],
    table_sections: list[dict[str, Any]],
    document_type: str | None,
    diagnosis: str | None,
    medications: list[dict[str, Any]],
) -> str | None:
    panels = list(dict.fromkeys(s["title"] for s in table_sections if s.get("title")))
    if panels:
        return _join_panels([_heading_case(t) for t in panels])

    heading = _printed_heading(lines)
    if heading and not _GENERIC_TITLE_RE.match(heading):
        return _heading_case(heading)

    # Generic or no heading: say what this one is about.
    is_prescription = document_type == "prescription" or (
        heading is not None and heading.lower() in ("rx", "prescription")
    )
    if is_prescription:
        base = "Prescription"
        subject = medications[0]["drug_name"] if medications else _subject(diagnosis)
    else:
        base = _heading_case(heading) if heading else _TITLE_TYPE_NAMES.get(document_type or "")
        subject = _subject(diagnosis)
    if base is None:
        return None
    return f"{base} - {subject}" if subject else base


# ── Document type ──────────────────────────────────────────────────────────

_TYPE_SIGNALS: dict[str, tuple[str, ...]] = {
    "lab_report": (
        r"reference (?:range|interval)",
        r"normal range",
        r"function test",
        r"\bcbc\b",
        r"ha?ematology",
        r"biochemistry",
        r"specimen",
        r"sample (?:received|collected)",
        r"lab(?:oratory)? report",
        r"test result",
        r"test report",
        r"rapid test|snap test",
        r"\bantigen\b|\bantibod(?:y|ies)\b|\belisa\b|\bpcr\b",
        r"urinalysis|urine (?:routine|analysis|examination)",
        r"stool (?:examination|test|analysis)|fa?ecal (?:examination|test|analysis|flotation)",
        r"blood count|ha?emogram",
        r"thyroid (?:profile|panel)",
        r"histopatholog\w*|cytolog(?:y|ical)|\bbiopsy\b|\bfnac\b",
        r"\bpathologist\b",
    ),
    "vet_visit": (r"clinical notes", r"consultation", r"case sheet", r"clinic(?:al)? report|visit report"),
    "prescription": (
        r"^\s*rx\b",
        r"\bprescription\b",
        # Shelter / hospital treatment sheets: the medicines given, dose by dose.
        r"treatment (?:sheet|chart|record|history)",
        r"(?:completed|administered) (?:treatment )?doses",
        r"medication administration",
    ),
    "vaccination": (
        r"vaccination (?:certificate|record|card)",
        r"vaccines? (?:given|administered)",
        r"immuni[sz]ation record",
        r"(?:batch|lot) no",
    ),
    "surgery": (
        r"operative report",
        r"surg(?:ery|ical) report",
        r"procedure performed",
        r"anaest?hesia (?:record|protocol)",
        r"post-?op(?:erative)? (?:notes|care)",
    ),
    "other": (
        r"radiograph",
        r"x-?ray report",
        r"ultrasound report",
        r"ultrasonograph\w*|sonograph\w*|\busg\b",
        r"echocardiograph\w*|\becho\b",
        r"radiology report",
        r"\binvoice\b",
        r"\bestimate\b",
    ),
}


def _title_lines(lines: list[str]) -> str:
    """The document's own headings near the top ("Radiology Report", "COMPLETE BLOOD
    COUNT", "Abdominal Ultrasonography") - what the document says it is, which
    outweighs words in its body."""
    titles = [
        line
        for line in lines[:15]
        if not _is_boilerplate(line)
        and ((_TITLE_RE.search(line) and len(line.split()) <= 6) or is_panel_title(line))
    ]
    heading = _printed_heading(lines)
    if heading and heading not in titles:
        titles.append(heading)
    return "\n".join(titles)


def _classify(
    body: str,
    titles: str,
    sections: dict[str, list[str]],
    result_rows: int,
    vaccinations: int,
) -> str | None:
    scores = {doc_type: 0 for doc_type in DOCUMENT_TYPES}
    for doc_type, signals in _TYPE_SIGNALS.items():
        for signal in signals:
            if re.search(signal, body, re.IGNORECASE | re.MULTILINE):
                scores[doc_type] += 1
            if titles and re.search(signal, titles, re.IGNORECASE | re.MULTILINE):
                scores[doc_type] += 2
    # A visit note is recognised by its clinical headings more than by any word.
    visit_headings = sum(1 for key in ("complaint", "observations", "diagnosis") if key in sections)
    scores["vet_visit"] += visit_headings
    if visit_headings and "medications" in sections:
        # A prescription block commonly follows visit history on handwritten
        # notes; it should not make the whole document classify as a prescription.
        scores["vet_visit"] += 1
    # Medicines listed under a visit's own diagnosis are that visit's treatment; only a
    # medicine list standing alone reads as a prescription.
    if "medications" in sections and not visit_headings:
        scores["prescription"] += 1
    if "procedures" in sections:
        scores["surgery"] += 1
    if result_rows >= 2:
        scores["lab_report"] += 2
    scores["vaccination"] += min(vaccinations, 2)

    best = max(scores.values())
    if best == 0:
        return None
    winners = [doc_type for doc_type, score in scores.items() if score == best]
    # A tie means the document reads as two different things - abstain for review
    # rather than pick by an arbitrary precedence.
    return winners[0] if len(winners) == 1 else None


# ── Tags (only the app's chips) ────────────────────────────────────────────

_TAG_RES: dict[str, re.Pattern[str]] = {
    tag: re.compile(pattern, re.IGNORECASE)
    for tag, pattern in {
        "Wellness": r"\bwellness\b|\bgeneral health (?:exam|check)",
        "Dental": r"\b(dental|teeth|tooth|tartar|gingiv\w*|periodont\w*|scaling|dentistry)\b",
        "Surgery": r"\b(surgery|surgical|operation|operative|spay\w*|neuter\w*|castrat\w*|"
        r"ovariohysterectomy|sutures?|stitches)\b",
        "Bloodwork": r"\b(cbc|blood (?:test|work|panel|profile|count|smear)|ha?ematology|"
        r"biochemistry|serum|liver function|kidney function|renal function|lft|kft)\b",
        "Vaccines": r"\b(vaccin\w*|immuni[sz]\w*|booster)\b",
        # "Urine routine examination" is a test name, not a routine visit.
        "Routine": r"(?<!urine )\b(routine|annual (?:check|exam|visit)\w*|health check\w*|check-?ups?)\b",
        "Preventive Care": r"\b(preventi\w+|de-?worm\w*|anthelmintic|heartworm prevent\w*|"
        r"flea (?:and|&) tick prevent\w*)\b",
        "Emergency": r"\b(emergency|urgent|critical care|casualty|triage)\b",
    }.items()
}


_NON_BLOOD_RE = re.compile(r"urine|urinalysis|stool|fa?ecal|faeces|feces", re.IGNORECASE)


def _tags(body: str, parameters: list[dict[str, Any]], document_type: str | None) -> list[str]:
    tags = {tag for tag, regex in _TAG_RES.items() if regex.search(body)}
    # A table of recognised blood analytes is bloodwork even if the report never says so
    # (urine and stool panels share analyte names like Glucose, so they don't count).
    if any(
        p.get("canonical_name") and p.get("section") and not _NON_BLOOD_RE.search(p["section"])
        for p in parameters
    ):
        tags.add("Bloodwork")
    if document_type == "vaccination":
        tags.add("Vaccines")
    if document_type == "surgery":
        tags.add("Surgery")
    return [tag for tag in UI_TAGS if tag in tags]


# ── Parameters ─────────────────────────────────────────────────────────────

_UNIT_IN_RANGE_RE = re.compile(r"\s*([a-zA-Zµ%][\w/%µ^*.]*(?:/[\w.]+)?)\s*$")
# "Rectal Temp = 101 *F". '=' is unambiguous; ':' is only trusted for vital-sign names,
# since "Registration Number: 1978" has the same shape.
_EQUALS_PAIR_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z .()/%-]{0,40}?)\s*=\s*(?P<value>[<>]?\d+(?:\.\d+)?)\s*(?P<unit>\S{0,12})\s*$"
)
_COLON_PAIR_RE = re.compile(
    r"^(?P<name>[A-Za-z][A-Za-z .()/%-]{0,40}?)\s*:\s*(?P<value>[<>]?\d+(?:\.\d+)?)\s*(?P<unit>\S{0,12})\s*$"
)
_VITAL_NAME_RE = re.compile(
    r"\b(temp(?:erature)?|weight|wt|heart rate|hr|pulse|resp(?:iration|iratory rate)?|rr|"
    r"crt|bcs|body condition|spo2|blood pressure|bp)\b",
    re.IGNORECASE,
)
_NOT_A_PARAMETER_RE = re.compile(
    r"\b(id|no|number|reg(?:istration)?|phone|mobile|contact|age|page|invoice|bill|amount)\b",
    re.IGNORECASE,
)


def _split_unit(normal_range: str) -> tuple[str, str]:
    """('2.2 – 4.0', 'g/dl') from '2.2 – 4.0 g/dl', keeping the lab's own casing."""
    m = _UNIT_IN_RANGE_RE.search(normal_range)
    if m is None or not any(c.isalpha() or c == "%" for c in m.group(1)):
        return normal_range.strip(), ""
    return normal_range[: m.start()].strip(), m.group(1)


def _table_parameters(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    parameters = []
    for section in sections:
        for row in section["parameters"]:
            if "reference_range" in row:
                reference_range, unit = row["reference_range"], row.get("unit_text", "")
            else:
                reference_range, unit = _split_unit(row.get("normal_range", ""))
            parameter = {
                "name": row["name"],
                "value": row["value"],
                "unit": unit,
                "reference_range": reference_range,
                "section": section.get("title"),
                # Only claimed when the printed range or H/L flag settles it.
                "abnormal": row.get("abnormal") if (reference_range or row.get("flag")) else None,
            }
            if row.get("flag"):
                parameter["flag"] = row["flag"]
            if row.get("canonical_name"):
                parameter["canonical_name"] = row["canonical_name"]
            parameters.append(parameter)
    return parameters


def _pair_parameter(line: str) -> dict[str, Any] | None:
    m = _EQUALS_PAIR_RE.match(line)
    if m is None:
        m = _COLON_PAIR_RE.match(line)
        if m is None or not _VITAL_NAME_RE.search(m.group("name")):
            return None
    name = m.group("name").strip()
    if _NOT_A_PARAMETER_RE.search(name):
        return None
    return {
        "name": name,
        "value": m.group("value"),
        "unit": m.group("unit"),
        "reference_range": "",
        "section": None,
        "abnormal": None,
    }


# ── Symptoms, directives, medications ─────────────────────────────────────

_NEGATED_RE = re.compile(r"^(no|not|nil|denies|without|absence of|negative for)\b", re.IGNORECASE)
# Statements that the pet is well are status, not symptoms.
_NORMAL_STATUS_RE = re.compile(
    r"^(?:activity and appetite|appetite and activity)\s*[-:]\s*normal\.?$|"
    r"^(active|alert|bright|responsive|eating (?:well|normally)|normal)\b[\s&,and]*"
    r"(active|alert|bright|responsive)?\.?$",
    re.IGNORECASE,
)
_REPORT_LEADIN_RE = re.compile(
    r"^(?:(?:owner |it was )?reported that (?:the )?pet has|owner reports?|presented with|"
    r"pet has|c/o)\s+",
    re.IGNORECASE,
)
_DIRECTIVE_RE = re.compile(
    r"\b(review|follow[- ]?up|re-?check|revisit|return|come back|repeat|continue|call|contact|"
    r"avoid|keep|apply|give|administer|monitor|restrict|schedule|book|removal|remove|next visit)\b",
    re.IGNORECASE,
)
# A procedure reported as done in the notes ("Antiseptic dressing done today.").
_PROCEDURE_DONE_RE = re.compile(
    r"\b(?:dressing|bandag\w*|sutur\w*|scaling|ear cleaning|wound cleaning|flushing|lancing|"
    r"debridement|drain\w*|catheteri[sz]\w*|enema|nebuli[sz]\w*|fluid therapy|"
    r"radiograph\w*|x-?ray|ultrasound|ultrasonograph\w*)\b.*\b(?:done|performed|carried out|"
    r"applied|given|placed|removed)\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=\.)\s+(?=[A-Z])")

_DOSE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:mg|mcg|µg|g|ml|iu|units?|tabs?|tablets?|caps?|drops?)(?:\s*/\s*kg)?\b",
    re.IGNORECASE,
)
_FREQUENCY_RE = re.compile(
    r"\b(SID|BID|TID|QID|q\d{1,2}h|OD|BD|TDS|QDS|EOD|PRN|once (?:a )?daily|twice (?:a )?daily|"
    r"thrice daily|once a day|twice a day|three times a day|every \d+ hours|[01]-[01]-[01])\b",
    re.IGNORECASE,
)
# Printed frequency -> the app's dropdown value. Anything unmapped stays as printed.
_FREQUENCY_CODES = {
    "sid": "SID", "od": "SID", "once daily": "SID", "once a daily": "SID", "once a day": "SID",
    "bid": "BID", "bd": "BID", "twice daily": "BID", "twice a daily": "BID", "twice a day": "BID",
    "tid": "TID", "tds": "TID", "thrice daily": "TID", "three times a day": "TID",
    "qid": "QID", "qds": "QID",
}
_DRUG_PREFIX_RE = re.compile(r"^(?:[-•*\d.)\s]+)?(?:tab|cap|syp|inj|oint|susp)\.?\s+", re.IGNORECASE)


def _symptoms(complaint_lines: list[str]) -> tuple[list[str], list[str]]:
    """(symptoms, leftover lines for clinical notes). Negated and 'well' statements are
    kept as notes so 'No emesis' never shows up as a symptom chip."""
    symptoms, leftover = [], []
    for line in complaint_lines:
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            sentence = sentence.strip()
            if not sentence:
                continue
            if _NEGATED_RE.search(sentence) or _NORMAL_STATUS_RE.match(sentence):
                leftover.append(sentence)
                continue
            text = _REPORT_LEADIN_RE.sub("", sentence).rstrip(".").strip()
            symptoms.append(text[:1].upper() + text[1:])
    return symptoms, leftover


def _medication(line: str) -> dict[str, Any] | None:
    dose = _DOSE_RE.search(line)
    frequency = _FREQUENCY_RE.search(line)
    if dose is None and frequency is None:
        # OCR often reads the drug name clearly but mangles the strength or route.
        # Preserve a name from a labelled Rx block, including any text after an
        # explicit separator, rather than silently dropping the whole entry.
        separated = re.split(r"\s+[-–—:]\s+", line, maxsplit=1)
        name_text = separated[0]
        raw_dose = separated[1].strip() if len(separated) == 2 else None
        drug_name = _DRUG_PREFIX_RE.sub("", name_text).strip(" -,:")
        if (
            not drug_name
            or not re.search(r"[A-Za-z]", drug_name)
            or re.match(r"^(?:\d+(?:\.\d+)?\s|po\b|sq\b|sc\b|iv\b|im\b)", drug_name, re.I)
            or re.fullmatch(r"(?:oral suspension|injectable|topically?)", drug_name, re.I)
        ):
            return None
        return {
            "drug_name": drug_name,
            "dosage": raw_dose,
            "frequency": None,
            "frequency_text": None,
        }

    cut = min(m.start() for m in (dose, frequency) if m is not None)
    drug_name = _DRUG_PREFIX_RE.sub("", line[:cut]).strip(" -,:")
    if not drug_name:
        return None
    frequency_text = frequency.group(1) if frequency else None
    return {
        "drug_name": drug_name,
        "dosage": dose.group(0) if dose else None,
        # Never defaulted: an unstated frequency is None, not SID.
        "frequency": _FREQUENCY_CODES.get(frequency_text.lower(), frequency_text) if frequency_text else None,
        "frequency_text": frequency_text,
    }


# ── Treatment sheets ───────────────────────────────────────────────────────
# One row per dose given, as shelter and hospital systems print them:
#   08/18/2022 Meloxidolor
#   11:03 AM 5 mg/mL Meloxicam injectable
#   Completed 0.84 mg SQ (subcutaneous) once a day in the morning (SID (AM))

_TREATMENT_SHEET_RE = re.compile(
    r"treatment (?:sheet|chart|record|history)|(?:completed|administered) (?:treatment )?doses|"
    r"medication administration",
    re.IGNORECASE,
)
_TREATMENT_ROW_RE = re.compile(r"^(?P<date>\d{1,2}[./-]\d{1,2}[./-]\d{2,4})\s+(?P<name>[A-Za-z].*)$")
_ROW_TIME_RE = re.compile(r"^\d{1,2}:\d{2}\s*(?:[AP]\.?M\.?)?\s*", re.IGNORECASE)
_ROW_STATUS_RE = re.compile(
    r"^(?:completed|done|given|administered|not given|skipped|missed|refused|pending)\b\s*", re.IGNORECASE
)
_ROW_END_RE = re.compile(r"https?://|www\.|page \d+ of \d+", re.IGNORECASE)
# Care given rather than a medicine ("Syringe feed", "Check bandage").
_CARE_TASK_RE = re.compile(
    r"\b(feed\w*|bandag\w*|dressing|walk\w*|clean\w*|check\w*|monitor\w*|bath\w*|groom\w*|"
    r"physio\w*|massage|weigh\w*|turn\w*|cold compress|warm compress|cone|e-?collar|fluids? check)\b",
    re.IGNORECASE,
)


_ROUTE_RE = re.compile(r"\b(PO|SQ|SC|SubQ|IV|IM|topical(?:ly)?|by mouth|oral(?:ly)?)\b")


def _treatment_rows(lines: list[str]) -> list[dict[str, Any]]:
    """Each dose row of a treatment sheet: its date, the treatment's name, and the text
    printed under it (product, dose, route, frequency), without times and statuses."""
    if not any(_TREATMENT_SHEET_RE.search(line) for line in lines):
        return []
    rows: list[dict[str, Any]] = []
    for line in lines:
        m = _TREATMENT_ROW_RE.match(line)
        if m:
            rows.append({"date": _parse_date(m.group("date")), "name": m.group("name").strip(), "detail": []})
            continue
        if not rows or _ROW_END_RE.search(line) or _is_boilerplate(line):
            continue
        rest = _ROW_STATUS_RE.sub("", _ROW_TIME_RE.sub("", line)).strip()
        if rest:
            rows[-1]["detail"].append(rest)
    return rows


def _treatment_items(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """(medications, care directives) from treatment rows, each listed once."""
    medications: list[dict[str, Any]] = []
    directives: list[str] = []
    seen: set[str] = set()
    for row in rows:
        detail = row["detail"]
        # The dose line says how it's given ("0.84 mg SQ ... once a day"); a product
        # line can also hold a strength ("5 mg/mL Meloxicam injectable").
        dose_line = (
            next((d for d in detail if _FREQUENCY_RE.search(d)), None)
            or next((d for d in detail if _DOSE_RE.search(d) and _ROUTE_RE.search(d)), None)
            or next((d for d in reversed(detail) if _DOSE_RE.search(d)), None)
        )
        product = " ".join(d for d in detail if d is not dose_line).strip()
        key = row["name"].lower()
        if key in seen:
            continue
        seen.add(key)
        if _CARE_TASK_RE.search(row["name"]):
            directives.append(f"{row['name']}: {dose_line}" if dose_line else row["name"])
            continue
        dose = _DOSE_RE.search(dose_line or "")
        frequency = _FREQUENCY_RE.search(dose_line or "")
        dosage = None
        if dose_line and dose:
            end = frequency.start() if frequency and frequency.start() > dose.start() else len(dose_line)
            dosage = re.sub(r"\s*\((?:by mouth|subcutaneous|intravenous|intramuscular|topical)\)", "",
                            dose_line[dose.start() : end], flags=re.IGNORECASE).strip(" ,;")
            dosage = re.sub(r"\s+(?:once|twice|three times|every)\b.*$", "", dosage, flags=re.IGNORECASE)
        frequency_text = frequency.group(1) if frequency else None
        medications.append({
            "drug_name": f"{row['name']} ({product})" if product else row["name"],
            "dosage": dosage,
            "frequency": _FREQUENCY_CODES.get(frequency_text.lower(), frequency_text.upper())
            if frequency_text else None,
            "frequency_text": dose_line,
        })
    return medications, directives


# ── Vaccinations ──────────────────────────────────────────────────────────

_VACCINE_NAME_RE = re.compile(
    r"\b(anti-?rabies|rabies|dhpp\w*|da2pp\w*|dhlpp\w*|parvo\w*|distemper|leptospir\w*|lepto|"
    r"bordetella|kennel cough|corona\w*|canine influenza|tricat\w*|fvrcp|felv|feline leuk\w*|"
    r"panleuk\w*|calici\w*|rhinotrach\w*|nobivac|canigen|megavac|vanguard|defensor|eurican|"
    r"recombitek|biocan|purevax|felocell|\d\s?-?in\s?-?1)\b",
    re.IGNORECASE,
)
_VACCINE_LABEL_RE = re.compile(r"^\s*(?:vaccines?|vaccinations?|immuni[sz]ations?)\s*[:\-–]\s*", re.I)
# Where a vaccine's name ends on a "Vaccine: X  Batch No: ..." line.
_VACCINE_FIELD_RE = re.compile(
    r"\s{2,}|\b(?:batch|lot|next due|due date|due on|due|next dose|date|given on|given|"
    r"administered|expiry|exp|mfg|manufacturer)\b",
    re.IGNORECASE,
)
_BATCH_RE = re.compile(r"\b(?:batch|lot)\s*(?:no\.?|number|#)?\s*[:\-]?\s*(?P<b>[A-Za-z0-9][\w/-]*)", re.I)
_NEXT_DUE_RE = re.compile(
    r"\b(?:next due|due date|due on|next dose|next vaccination|booster due|due)\s*[:\-]?\s*", re.I
)


def _vaccination(sentence: str) -> dict[str, Any] | None:
    labelled = _VACCINE_LABEL_RE.match(sentence)
    if labelled is None and not _VACCINE_NAME_RE.search(sentence):
        return None
    rest = sentence[labelled.end() :] if labelled else sentence

    next_due = None
    due = _NEXT_DUE_RE.search(rest)
    if due:
        next_due = _parse_date(rest[due.end() : due.end() + 25])
    batch = _BATCH_RE.search(rest)
    given_text = rest[: due.start()] if due else rest
    date_given = _parse_date(given_text)

    # The name is everything before the first other field or date on the line.
    cut = len(rest)
    for regex in (_VACCINE_FIELD_RE, *_DATE_RES):
        m = regex.search(rest)
        if m and m.start() > 0:
            cut = min(cut, m.start())
    name = re.sub(r"\bvaccin\w*\b", "", rest[:cut], flags=re.I).strip(" .,:-–")
    has_details = date_given or next_due or batch or "vaccin" in sentence.lower()
    if not name or (labelled is None and not has_details):
        return None
    return {
        "vaccine": name,
        "date_given": date_given,
        "batch": batch.group("b") if batch else None,
        "next_due": next_due,
    }


def _vaccinations(lines: list[str]) -> list[dict[str, Any]]:
    found = []
    for line in lines:
        if _TITLE_RE.fullmatch(line.strip()):
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            vaccination = _vaccination(sentence.strip())
            if vaccination is not None:
                found.append(vaccination)
    return found


# ── Assembly ───────────────────────────────────────────────────────────────


def _body_lines(lines: list[str]) -> list[str]:
    """Lines from the first heading/section on, without boilerplate. The letterhead above
    it lists the clinicians' specialties ("Veterinary Surgery & Radiology"), which would
    otherwise tag every record from that clinic."""
    start = 0
    for i, line in enumerate(lines):
        if _section_label(line) or _TITLE_RE.search(line) or is_panel_title(line) or is_header_line(line):
            start = i
            break
    return [line for line in lines[start:] if not _is_boilerplate(line)]


def build_record_card(
    text: str,
    table_sections: list[dict[str, Any]] | None = None,
    extraction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The form-shaped record. `table_sections` are lab tables already read from the PDF's
    geometry; without them, tables are parsed from `text`."""
    lines = _lines(text)
    if not table_sections:
        table_sections = sections_from_lines(lines)
    for section in table_sections:
        annotate_parameters(section["parameters"])

    body = _body_lines(lines)
    body_text = "\n".join(body)
    sections = _labelled_sections(lines)

    parameters = _table_parameters(table_sections)
    pair_lines: set[str] = set()
    for line in body:
        pair = _pair_parameter(line)
        if pair is not None:
            parameters.append(pair)
            pair_lines.add(line)

    symptoms, complaint_leftover = _symptoms(sections.get("complaint", []))

    notes, directives = [], []
    for line in sections.get("notes", []):
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            (directives if _DIRECTIVE_RE.search(sentence) else notes).append(sentence.strip())

    medication_lines = sections.get("medications", [])
    medication_rows = [(line, _medication(line)) for line in medication_lines]
    medications = [medication for _, medication in medication_rows if medication]
    unparsed_prescriptions = [
        line for line, medication in medication_rows if medication is None
    ]

    rows = _treatment_rows(lines)
    if rows:
        row_medications, care = _treatment_items(rows)
        medications += row_medications
        directives += care

    directives += sections.get("follow_up", [])

    clinical_notes = complaint_leftover + [
        line for line in sections.get("observations", []) if line not in pair_lines
    ] + sections.get("pathology", []) + notes
    if unparsed_prescriptions:
        clinical_notes.append(
            "Prescription text (verify): " + " ".join(unparsed_prescriptions)
        )
    diagnosis = " ".join(sections.get("diagnosis", [])).strip()
    results_notes = " ".join(sections.get("results_notes", [])).strip()

    vaccinations = _vaccinations(body)
    document_type = _classify(
        body_text,
        _title_lines(lines),
        sections,
        sum(len(s["parameters"]) for s in table_sections),
        len(vaccinations),
    )

    return {
        "document_type": document_type,
        # A treatment sheet's rows are dated; its newest row is the record's date.
        "visit_date": _find_date(text) or next((r["date"] for r in rows if r["date"]), None),
        "document_title": _find_title(lines, table_sections, document_type, diagnosis or None, medications),
        "clinic_provider": _find_provider(lines),
        "tags": _tags(body_text, parameters, document_type),
        "primary_diagnosis": diagnosis or None,
        "parameters": parameters,
        "results_notes": results_notes or None,
        "symptoms": symptoms,
        "medications": medications,
        "clinical_notes": "\n".join(clinical_notes) or None,
        "clinical_directives": directives,
        "vaccinations": vaccinations,
        # Also left in the notes, which the form shows; it has no procedures field yet.
        "procedures": sections.get("procedures", []) + [n for n in notes if _PROCEDURE_DONE_RE.search(n)],
        "extraction": extraction or {"source": "text", "strategy": "flattened_text"},
        # Previous card shape, kept until the app reads the fields above.
        "type": document_type if document_type in ("lab_report", "vet_visit") else "unknown",
        "sections": table_sections,
    }


def build_record_from_pdf(pdf_bytes: bytes, fallback_text: str | None = None) -> dict[str, Any] | None:
    """Reads both the PDF's tables and its own text layer, so a PDF needs nothing from
    the app. Returns None only for a scanned PDF (no text layer, no tables) whose OCR
    text hasn't been submitted yet."""
    table_sections, strategy = extract_lab_sections_from_pdf(pdf_bytes)
    pdf_text = extract_pdf_text(pdf_bytes)
    text = pdf_text if pdf_text.strip() else (fallback_text or "")
    if not text.strip() and not table_sections:
        return None
    extraction = {
        "source": "pdf" if (pdf_text.strip() or table_sections) else "text",
        "strategy": strategy or ("pdf_text" if pdf_text.strip() else "flattened_text"),
    }
    return build_record_card(text, table_sections, extraction)


def build_record_from_text(text: str) -> dict[str, Any]:
    return build_record_card(text)


def build_record_from_spreadsheet(data: bytes) -> dict[str, Any] | None:
    """A lab report exported as CSV/TSV (see csv_report). None when the file holds no
    text at all."""
    text, sections = read_spreadsheet_report(data)
    if not text.strip():
        return None
    return build_record_card(text, sections, {"source": "csv", "strategy": "csv_columns"})
