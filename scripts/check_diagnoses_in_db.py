#!/usr/bin/env python3
"""
Diagnostic script: Check if diagnoses are stored in the database

Run this to understand:
  1. How many documents are in the database?
  2. How many have parsed_result?
  3. How many have primary_diagnosis?
  4. What's the distribution of diagnoses?
  5. Is there enough data for v2.0 training?

Usage:
  cd AryaPet-EBS-Deploy
  python scripts/check_diagnoses_in_db.py
"""

import asyncio
import json
from collections import Counter
from pathlib import Path

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

from app.config import build_database_url, get_settings
from app.db.models.document import Document

async def check_diagnoses():
    """Analyze what diagnoses are in the database"""
    
    # Setup database connection
    settings = get_settings()
    database_url = build_database_url(settings)
    
    print(f"📊 Connecting to: {database_url.split('@')[1] if '@' in database_url else 'unknown'}")
    print()
    
    engine = create_async_engine(database_url, echo=False)
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    
    async with async_session() as db:
        # Query 1: Total documents
        total_count = await db.scalar(select(func.count(Document.id)))
        print(f"📄 Total documents in DB: {total_count}")
        
        # Query 2: Documents by status
        result = await db.execute(
            select(Document.status, func.count(Document.id))
            .group_by(Document.status)
        )
        status_counts = result.all()
        print(f"\n📊 Documents by status:")
        for status, count in status_counts:
            print(f"   • {status}: {count}")
        
        # Query 3: Documents with parsed_result
        parsed_count = await db.scalar(
            select(func.count(Document.id))
            .where(Document.parsed_result != None)
        )
        print(f"\n✅ Documents with parsed_result: {parsed_count}")
        print(f"   ({100*parsed_count/total_count:.1f}% of all documents)")
        
        # Query 4: Get all completed documents with diagnoses
        result = await db.execute(
            select(Document.parsed_result)
            .where(Document.status == "completed")
            .where(Document.parsed_result != None)
        )
        
        diagnoses = []
        documents_with_diagnosis = 0
        
        for (parsed_result,) in result:
            if parsed_result and "primary_diagnosis" in parsed_result:
                diagnosis = parsed_result.get("primary_diagnosis")
                if diagnosis:  # Not None or empty
                    diagnoses.append(diagnosis)
                    documents_with_diagnosis += 1
        
        print(f"\n🏥 Documents with primary_diagnosis: {documents_with_diagnosis}")
        
        if not diagnoses:
            print("\n❌ NO DIAGNOSES FOUND IN DATABASE!")
            print("   Your v2.0 plan needs real data to train on.")
            print("   Check:")
            print("   1. Are documents being processed (status = 'completed')?")
            print("   2. Is parsed_result being populated?")
            print("   3. Is primary_diagnosis field present?")
        else:
            print(f"   Found {len(diagnoses)} diagnosis entries")
            
            # Query 5: Unique diagnoses
            unique_diagnoses = set(diagnoses)
            print(f"\n🎯 Unique diagnoses: {len(unique_diagnoses)}")
            print(f"   Average per diagnosis: {len(diagnoses) / len(unique_diagnoses):.1f} occurrences")
            
            # Query 6: Top diagnoses
            diagnosis_counts = Counter(diagnoses)
            print(f"\n📈 Top 10 most common diagnoses:")
            for diagnosis, count in diagnosis_counts.most_common(10):
                print(f"   • {diagnosis}: {count} occurrences")
            
            # Query 7: Distribution
            print(f"\n📊 Diagnosis frequency distribution:")
            freq_dist = Counter(diagnosis_counts.values())
            for freq in sorted(freq_dist.keys()):
                count = freq_dist[freq]
                print(f"   • Diagnoses with {freq} occurrence(s): {count}")
            
            # Query 8: Data quality check
            print(f"\n🔍 Data quality check:")
            
            # Empty diagnoses
            empty_count = sum(1 for d in diagnoses if not d.strip())
            print(f"   • Empty diagnoses: {empty_count}")
            
            # Very short diagnoses
            short_count = sum(1 for d in diagnoses if len(d) < 3)
            print(f"   • Very short (<3 chars): {short_count}")
            
            # Case variations of same diagnosis
            lower_diagnoses = [d.lower() for d in diagnoses]
            case_sensitive_unique = len(set(diagnoses))
            case_insensitive_unique = len(set(lower_diagnoses))
            duplicates_from_case = case_sensitive_unique - case_insensitive_unique
            print(f"   • Case-only variations: {duplicates_from_case}")
            
            # Ready for training?
            print(f"\n🚀 Ready for v2.0 training?")
            if len(unique_diagnoses) >= 50 and len(diagnoses) >= 100:
                print(f"   ✅ YES! Sufficient data:")
                print(f"      - {len(unique_diagnoses)} unique diagnoses")
                print(f"      - {len(diagnoses)} total diagnosis entries")
                print(f"      - Good for training v2.0")
            elif len(unique_diagnoses) >= 20 and len(diagnoses) >= 50:
                print(f"   ⚠️  MARGINAL - Limited but could work:")
                print(f"      - {len(unique_diagnoses)} unique diagnoses")
                print(f"      - {len(diagnoses)} total entries")
                print(f"      - Consider collecting more data first")
            else:
                print(f"   ❌ NO - Insufficient data:")
                print(f"      - {len(unique_diagnoses)} unique diagnoses")
                print(f"      - {len(diagnoses)} total entries")
                print(f"      - Need at least 50 unique and 100+ entries")
            
            # Save diagnoses to file for reference
            output_file = Path("eval/private/diagnoses_from_db.txt")
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text("\n".join(sorted(unique_diagnoses)))
            print(f"\n💾 Saved unique diagnoses to: {output_file}")
    
    await engine.dispose()

if __name__ == "__main__":
    asyncio.run(check_diagnoses())
