"""Bounded manuscript inputs, indexed citations and deterministic figure rendering."""
import base64
import csv
from hashlib import sha256
from io import StringIO
import math
from pathlib import Path

import pymupdf

from .manuscript_plan import VERIFIED_IDENTITIES
from .studio_writing import WritingProviderError, retrieve

UPSTREAM = "d9bae997e793a015ed38bb1605be9eb58c00284f"
TEMPLATES = Path(__file__).resolve().parents[1] / "vendor" / "paper_orchestra" / "templates"


def snapshot(project, materials, selected=None):
    fields = ("topic", "title", "researchQuestions", "objectives", "paperType", "direction", "domain",
              "problem", "decisions", "findings", "contribution")
    idea = {key: str(project.get(key) or "")[:2300] for key in fields}
    approved = set(project.get("approved", []))
    references = [{"id": row["id"], "paperId": row.get("paperId"), "title": str(row.get("title", ""))[:350]}
                  for row in project.get("candidates", []) if row["id"] in approved][:12]
    sections = [{"id": row["id"], "title": row["title"][:120], "body": row["body"][:4500]}
                for row in project.get("sections", []) if row["title"].strip()]
    if selected and all(row["id"] != selected for row in sections[:16]):
        sections = sections[:15] + [row for row in sections[16:] if row["id"] == selected]
    return {"idea": idea, "references": references, "sections": sections[:16], "materials": materials,
            "gaps": [row.get("description", "")[:350] for row in project.get("gaps", [])[:8]],
            "trace": [{"name": row.get("name", "")[:120], "page": row.get("page")}
                      for row in project.get("trace", []) if row.get("detected")][:10]}


def version(paper):
    return ["index-v2", *(str(paper.get(key) or "") for key in
                           ("file_hash", "index_updated_at", "embedding_model", "chunk_count"))]


def source_versions_match(expected, papers):
    if expected.keys() != papers.keys():
        return False
    for key, paper in papers.items():
        current = version(paper)
        if len(expected[key]) == 4:
            # Runs created before index versions used the document update time.
            current = [str(paper.get(field) or "") for field in
                       ("file_hash", "updated_at", "embedding_model", "chunk_count")]
        if expected[key] != current:
            return False
    return True


def build_context(ingestion, owner, snapshot, papers, heading, instructions, *, per_paper=3):
    idea = snapshot["idea"]
    query = " ".join((heading, idea["topic"], idea["researchQuestions"], idea["objectives"], instructions))[:1200]
    sources = sorted(papers.values(), key=lambda paper:
                     (paper.get("publication_identity") or {}).get("status") not in VERIFIED_IDENTITIES)
    rows, failures, cached = retrieve(ingestion, owner, sources, query, per_paper=per_paper)
    approved = {ref["paperId"]: ref for ref in snapshot["references"] if ref["paperId"] in papers}
    bank = {}
    for index, (paper_id, paper) in enumerate(papers.items(), 1):
        metadata = paper.get("publication_identity") or {}
        authors = metadata.get("authors")
        bank[paper_id] = {"key": f"r{index}", "source_id": approved[paper_id]["id"],
            "title": (metadata.get("title") or approved[paper_id]["title"])[:350],
            "authors": [str(author)[:90] for author in authors[:8]] if isinstance(authors, list) else [],
            "year": metadata.get("year"), "venue": metadata.get("venue"), "doi": metadata.get("doi"),
            "identity": metadata.get("status", "library_record")}
    evidence = []
    for index, (paper_id, chunk) in enumerate(rows, 1):
        if chunk.page_number <= 0 and not chunk.section:
            continue
        evidence.append({"alias": f"p{index}", "id": f"{paper_id}:{chunk.chunk_index}:{chunk.content_hash}",
                         "source_id": bank[paper_id]["source_id"], "paper_id": paper_id,
                         "identity": bank[paper_id]["identity"], "title": bank[paper_id]["title"],
                         "page": chunk.page_number if chunk.page_number > 0 else None, "section": chunk.section,
                         "experiment": getattr(chunk, "experiment", None),
                         "source_format": "pdf" if chunk.page_number > 0 else "xml",
                         "version": version(papers[paper_id]), "text": chunk.text[:1200]})
    return {"evidence": evidence, "citation_bank": {row["key"]: row for row in bank.values()},
            "cache_hit": cached, "failed_sources": failures, "source_versions": {key: version(paper) for key, paper in papers.items()}}


def figure_data(options):
    kind = options["chart"]
    source = options.get("data_csv", "").strip()
    if kind == "conceptual":
        nodes = [item.strip() for item in options.get("concepts", "").splitlines() if item.strip()]
        if not 2 <= len(nodes) <= 6 or any(len(node) > 60 for node in nodes):
            raise WritingProviderError("conceptual_relationships_required")
        return nodes
    try:
        reader = csv.DictReader(StringIO(source))
        x_name, y_name = options["x"], options["y"]
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError()
        if not y_name or y_name not in reader.fieldnames or (kind != "distribution" and x_name not in reader.fieldnames):
            raise ValueError()
        points = []
        for index, row in enumerate(reader, 1):
            if index > 150 or None in row:
                raise ValueError()
            x = index if kind == "distribution" else row[x_name]
            x = " ".join(x.split())[:40] if kind == "bar" else float(x)
            y = float(row[y_name])
            if (isinstance(x, float) and (not math.isfinite(x) or abs(x) > 1e15)) or not math.isfinite(y) or abs(y) > 1e15:
                raise ValueError()
            if kind == "bar" and (not x or len(points) >= 15):
                raise ValueError()
            points.append([x, y])
        if not points:
            raise ValueError()
        return points
    except (ValueError, KeyError, AttributeError, TypeError, csv.Error):
        raise WritingProviderError("valid_author_csv_required") from None


def render_figure(options):
    rows = figure_data(options)
    kind = options["chart"]
    ink, accent, edge = (.12, .16, .18), (.20, .32, .87), (.77, .80, .85)
    with pymupdf.open() as doc:
        page = doc.new_page(width=720, height=430)
        page.insert_text((30, 42), options["title"][:85], fontsize=19, color=ink)
        if kind == "conceptual":
            for index, label in enumerate(rows):
                top = 70 + index * 51
                page.draw_rect((200, top, 520, top + 32), color=accent, fill=(.94, .95, 1))
                page.insert_textbox((211, top + 7, 509, top + 30), label, fontsize=11, color=ink, align=1)
                if index < len(rows) - 1:
                    page.draw_line((360, top + 32), (360, top + 51), color=accent)
                    page.draw_polyline([(355, top + 45), (360, top + 51), (365, top + 45)], color=accent)
        else:
            points = rows
            if kind == "distribution":
                samples = [row[1] for row in rows]
                low, high = min(samples), max(samples)
                buckets = min(10, max(2, round(math.sqrt(len(samples)))))
                stride = (high - low) / buckets or 1
                counts = [0] * buckets
                for value in samples:
                    counts[min(buckets - 1, int((value - low) / stride))] += 1
                points = [[f"{low + index * stride:.3g}", count] for index, count in enumerate(counts)]
            categorical = kind in {"bar", "distribution"}
            ys = [row[1] for row in points] + ([0] if categorical else [])
            ymin, ymax = min(ys), max(ys)
            if ymin == ymax:
                ymin, ymax = ymin - 1, ymax + 1
            xs = list(range(len(points))) if categorical else [row[0] for row in points]
            xlow, xhigh = min(xs), max(xs)
            y_pixel = lambda val: 350 - 270 * (val - ymin) / (ymax - ymin)
            bar_width = 590 / len(points) * .57
            x_pixels = [85 + 590 * ((index + .5) / len(points) if categorical else
                        (x - xlow) / (xhigh - xlow) if xlow != xhigh else .5) for index, x in enumerate(xs)]
            for step in range(6):
                value = ymin + (ymax - ymin) * step / 5
                y = y_pixel(value)
                page.draw_line((85, y), (675, y), color=edge, width=.6)
                page.insert_text((27, y + 3), f"{value:.4g}", fontsize=9, color=ink)
            coords = list(zip(x_pixels, map(y_pixel, [row[1] for row in points])))
            if categorical:
                for index, (x, y) in enumerate(coords):
                    zero = y_pixel(0)
                    page.draw_rect((x - bar_width/2, min(y, zero), x + bar_width/2, max(y, zero) or 1), color=accent, fill=accent)
                    page.insert_text((x - 10, 370), str(points[index][0])[:9], color=ink, fontsize=8)
            else:
                if kind == "line" and len(coords) > 1:
                    page.draw_polyline(coords, color=accent, width=1.7)
                for point in coords:
                    page.draw_circle(point, 3.7, color=accent, fill=accent)
                page.insert_text((85, 371), f"{xlow:.4g}", color=ink, fontsize=9)
                page.insert_text((641, 371), f"{xhigh:.4g}", color=ink, fontsize=9)
            xlabel = options["x"] if kind != "distribution" else options["y"]
            ylabel = options["y"] if kind != "distribution" else "Frequency"
            page.insert_text((85, 399), f"{xlabel}  /  {ylabel}"[:100], color=ink, fontsize=11)
        encoded = base64.b64encode(page.get_pixmap().tobytes("png")).decode()
    return {"kind": "figure", "chart": kind, "title": options["title"], "caption": options.get("caption", ""),
            "source": "author_relationships" if kind == "conceptual" else "author_csv", "x": options.get("x"),
            "y": options.get("y"), "units": options.get("units", ""), "version": 1,
            "renderer": "orchestra_materials.render_figure", "data_digest": sha256(repr(rows).encode()).hexdigest(),
            "image_png": encoded, "row_count": len(rows)}
