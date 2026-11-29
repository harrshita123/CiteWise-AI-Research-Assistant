"""Independent public PDFs and deterministic controls. Run from backend with PYTHONPATH=."""
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

from app.services.document_classification import classify_document
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService
from app.services.publication_identity import extract_identity_input, verify_identity_input
from benchmarks.pdf_metadata.holdout import fetch

CASES = [
    ("Computer science", "https://aclanthology.org/2020.acl-main.208/"),
    ("Physics", "https://arxiv.org/abs/1904.11621"),
    ("Mathematics", "https://arxiv.org/abs/1509.05363"),
    ("Medicine", "https://journals.plos.org/plosmedicine/article?id=10.1371/journal.pmed.1002836"),
    ("Biology", "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.2000096"),
    ("Psychology", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0297876"),
    ("Engineering", "https://arxiv.org/abs/1804.02767"),
    ("Social sciences", "https://eprints.whiterose.ac.uk/119814/",
     "https://eprints.whiterose.ac.uk/119814/1/Establishing%20the%20role%20and%20impact%20of%20academic%20librarians%20in%20supporting%20open%20research%20-%20a%20case%20study%20at%20Leeds%20Beckett%20University%2C%20UK.pdf"),
    ("Economics", "https://www.nber.org/papers/w32487",
     "https://www.nber.org/system/files/working_papers/w32487/w32487.pdf"),
    ("Systematic review", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0256828"),
]
LIVE = {"Computer science", "Mathematics", "Social sciences", "Biology reserve", "Physics reserve"}
RECOVERY = [
    ("Biology reserve", "https://journals.plos.org/plosbiology/article?id=10.1371/journal.pbio.3001881"),
    next(case for case in CASES if case[0] == "Social sciences"),
]

PHYSICS_RESERVE = [("Physics reserve", "https://arxiv.org/abs/2009.01075")]

BASELINE = [
    case for case in CASES if case[0] not in {"Biology", "Physics"}
] + [RECOVERY[0], *PHYSICS_RESERVE]
FRESH = [
    ("Fresh conference", "https://aclanthology.org/2021.acl-long.353/"),
    ("Fresh clinical review", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0258460"),
    ("Fresh engineering preprint", "https://arxiv.org/abs/1905.11946"),
]

CONTROLS = [
    ("Certificate", "not_research_paper",
     "Certificate of Achievement\nAwarded to Alex Morgan who has completed a workplace safety workshop."),
    ("Résumé", "not_research_paper",
     "Curriculum Vitae\nAlex Morgan\nWork Experience\nExtensive service in municipal planning.\nEducation\nPublic management training."),
    ("Admission", "not_research_paper",
     "Offer of Admission\nYou are admitted to the summer programme for the upcoming academic year."),
    ("Invoice", "not_research_paper",
     "Invoice 118\nBill to City Services. The amount due includes freight and service charges."),
    ("Borrowed DOI", "not_research_paper",
     "Office Memorandum\nSubject: Change in office hours for all staff.\nhttps://doi.org/10.1371/journal.pone.0256828"),
    ("Fabricated academic styling", "inconclusive",
     "Outline of an Investigation of Local Conditions\nTaylor Reed\nAbstract: Place final content in this template."),
    ("Sparse manuscript", "inconclusive", "Potential study. Some observations are still missing."),
    ("Image-only scan", "inconclusive", "Research notes from the anonymous archive."),
]


def control(label, expected, value):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_textbox(pymupdf.Rect(40, 40, 550, 750), value)
        if label == "Image-only scan":
            with pymupdf.open() as raster:
                raster_page = raster.new_page()
                raster_page.insert_image(raster_page.rect, pixmap=page.get_pixmap())
                identity = extract_identity_input(raster.tobytes(), include_tail=True)
        else:
            identity = extract_identity_input(doc.tobytes(), include_tail=True)
    return {"control": label, "expected": expected, "classification": classify_document(identity)[0]}


def main():
    stabilize = "--stabilize" in sys.argv
    fresh = "--fresh" in sys.argv
    physics = "--physics-reserve" in sys.argv
    recover = "--recover-access" in sys.argv
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(fetch, FRESH if fresh else BASELINE if stabilize else PHYSICS_RESERVE if physics else RECOVERY if recover else CASES))
    service = PaperDiscoveryService(AcademicClient())
    live = {"Fresh engineering preprint"} if fresh else LIVE
    for row, identity in rows:
        if identity and row.get("classification") == "research_paper" and row["discipline"] in live:
            result = verify_identity_input(identity, service)
            row["verification"] = result
            if "/abs/" in row["reference"]:
                expected = row["reference"].split("/abs/")[-1]
                row["correct_identity"] = (
                    re.sub(r"v\d+$", "", result.get("arxiv_id") or "") == expected
                    or bool(row.get("doi") and result.get("doi") == row["doi"]
                            and row["extracted"].get("doi") == row["doi"]))
            elif row.get("doi"):
                row["correct_identity"] = result.get("doi") == row["doi"]
        print(row["discipline"], row.get("classification", row.get("error")),
              row.get("verification", {}).get("status"), flush=True)
    report = {"papers": [row for row, _ in rows], "controls": [control(*case) for case in CONTROLS]}
    output = ("fresh_results.json" if fresh else "stabilization_results.json" if stabilize else
              "physics_reserve.json" if physics else "access_recovery.json" if recover else "results.json")
    Path(__file__).with_name(output).write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
