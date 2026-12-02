"""Count work events in an API log segment: anything beyond page loads, sessions and draft saves is listed.

Usage: python count_work.py <log> [<start_line>]"""
import json, re, sys
from collections import Counter
IGNORED = {"http_request", "session_validation", "studio_draft_save", "auth_result", "auth_database", "auth_attempt",
           "session_created", "application_start", "configuration_validation", "database_startup", "database_indexes",
           "research_services", "storage_configuration", "provider_configuration", "studio_provider_preflight",
           "api_ready", "studio_api_response", "recommendation_api_response", "recommendation_paper_lookup",
           "recommendation_request", "recommendation_cache", "mongo_connection", "application_shutdown"}
lines = open(sys.argv[1], errors="replace").read().splitlines()[int(sys.argv[2]) if len(sys.argv) > 2 else 0:]
events = Counter()
for line in lines:
    match = re.search(r'\{"event":.*\}', line)
    if not match:
        continue
    try:
        row = json.loads(match.group(0))
    except ValueError:
        continue
    name = row.get("event")
    if name == "recommendation_cache":
        events[f"recommendation_cache:{row.get('cache')}"] += 1
    elif name not in IGNORED:
        events[name] += 1
print(json.dumps(dict(events.most_common()), indent=1))
