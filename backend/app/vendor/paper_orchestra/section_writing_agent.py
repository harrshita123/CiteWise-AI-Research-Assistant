# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Modified for CiteWise: retained upstream methods, removed ambient clients, disk I/O,
# and upstream execution paths. Agent dispatch lives in services/orchestra_agents.py.

from typing import Dict, List

class SectionWritingAgent:
    def _format_figures_context(self, figures_info: List[Dict]) -> str:
        """
        Parses the specific figures_info.json format.
        Extracts 'name' -> used as filename (now includes extension).
        Extracts 'caption' -> used as caption.
        """
        if not figures_info:
            return "No figures provided."

        context = "### AVAILABLE FIGURES LIST\n"
        for idx, fig in enumerate(figures_info, 1):
            name = fig.get("name", f"figure_{idx}.jpg")
            if (
                name
                and not name.endswith(".png")
                and not name.endswith(".jpg")
                and not name.endswith(".pdf")
            ):
                name += ".png"
            caption = fig.get("caption", "No caption provided.")

            context += f"Item {idx}:\n"
            context += f"  - Filename: {name}\n"
            context += f"  - Caption: {caption}\n"
            context += "--------------------------------------------------\n"
        return context

    def _format_citation_library(self, citation_map: Dict) -> str:
        if not citation_map:
            return "No citation data provided."

        context = "### REFERENCE LIBRARY (Use these keys for \\cite{})\n"
        for key, data in citation_map.items():
            title = data.get("title", "Unknown Title")
            authors_list = data.get("authors", [])
            authors = ", ".join(authors_list[:3])
            if len(authors_list) > 3:
                authors += " et al."
            year = data.get("year", "N/A")
            abstract = data.get("abstract", "No abstract available.")

            context += f"--- Key: {key} ---\n"
            context += f"Title: {title}\n"
            context += f"Authors: {authors} ({year})\n"
            context += f"Abstract: {abstract}\n\n"
        return context

