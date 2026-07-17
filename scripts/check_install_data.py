"""Count how many skills with install data are in the homepage RSC payload."""
import json, re, sys
from urllib.request import urlopen

try:
    resp = urlopen("https://www.skills.sh", timeout=30)
    html = resp.read().decode("utf-8")
except Exception as e:
    print(f"Fetch failed: {e}")
    sys.exit(1)

# Extract initialSkills from RSC payload (same logic as spider)
push_marker = 'self.__next_f.push([1,'
search_start = 0
all_skills = []

while True:
    start = html.find(push_marker, search_start)
    if start == -1:
        break
    content_start = start + len(push_marker) + 1
    i = content_start
    while i < len(html):
        if html[i] == '\\':
            i += 2
            continue
        if html[i] == '"' and i + 1 < len(html) and html[i + 1] == ']':
            raw_payload = html[content_start:i]
            break
        i += 1
    else:
        break
    search_start = i + 2
    try:
        decoded = raw_payload.encode().decode("unicode_escape")
    except Exception:
        continue
    if "initialSkills" not in decoded:
        continue
    array_marker = '"initialSkills":['
    arr_start = decoded.find(array_marker)
    if arr_start == -1:
        continue
    arr_start += len(array_marker)
    depth = 1
    i = arr_start
    in_string = False
    escape = False
    while i < len(decoded) and depth > 0:
        ch = decoded[i]
        if escape:
            escape = False
            i += 1
            continue
        if ch == '\\':
            escape = True
            i += 1
            continue
        if ch == '"':
            in_string = not in_string
            i += 1
            continue
        if not in_string:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
        i += 1
    if depth != 0:
        continue
    raw_array = decoded[arr_start:i - 1]
    try:
        skills = json.loads("[" + raw_array + "]")
    except json.JSONDecodeError:
        continue
    all_skills = skills
    break

print(f"Total skills in initialSkills: {len(all_skills)}")

# Analyze install data
has_installs = sum(1 for s in all_skills if s.get('installs', 0) > 0)
has_weekly = sum(1 for s in all_skills if s.get('weeklyInstalls'))
has_official = sum(1 for s in all_skills if s.get('isOfficial'))
has_source = sum(1 for s in all_skills if '/' in s.get('source', ''))
has_name = sum(1 for s in all_skills if s.get('name'))
has_skillid = sum(1 for s in all_skills if s.get('skillId'))

print(f"With installs > 0:      {has_installs}")
print(f"With weeklyInstalls:    {has_weekly}")
print(f"Is official:            {has_official}")
print(f"With valid source:      {has_source}")
print(f"With display name:      {has_name}")
print(f"With skillId:           {has_skillid}")

# Show install range
installs_list = [s.get('installs', 0) for s in all_skills]
if installs_list:
    print(f"\nInstall range: {min(installs_list)} ~ {max(installs_list):,}")
    print(f"Median installs: {sorted(installs_list)[len(installs_list)//2]:,}")

# Show all fields in first skill
if all_skills:
    print(f"\nSample skill keys: {list(all_skills[0].keys())}")
    print(f"Sample skill data: {json.dumps(all_skills[0], indent=2, ensure_ascii=False)[:500]}")
