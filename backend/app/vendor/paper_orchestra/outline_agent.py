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

# Modified for CiteWise: materials are supplied in memory and model dispatch is injected.
from .prompts.outline_agent import outline_agent_system_prompt


class OutlineAgent:
    def __init__(self, dispatch, cutoff_date):
        self.dispatch = dispatch
        self.cutoff_date = cutoff_date

    def run(self, idea, experimental_log, template, guidelines, evidence, schema):
        prompt = outline_agent_system_prompt.format(cutoff_date=self.cutoff_date)
        contents = {"idea.md": idea, "experimental_log.md": experimental_log,
                    "template.tex": template, "conference_guidelines.md": guidelines,
                    "approved_evidence": evidence}
        return self.dispatch(prompt, contents, schema)
