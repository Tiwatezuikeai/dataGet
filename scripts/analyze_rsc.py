"""Analyze RSC data from skills.sh homepage and compare with sitemap."""
import json
import re
import urllib.request


def extract_initial_skills(html: str) -> list[dict]:
    push_marker = 'self.__next_f.push([1,'
    search_start = 0

    while True:
        start = html.find(push_marker, search_start)
        if start == -1:
            break
        content_start = start + len(push_marker) + 1
        i = content_start
        while i < len(html):
            if html[i] == "\\":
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
            if ch == "\\":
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
            return json.loads("[" + raw_array + "]")
        except json.JSONDecodeError:
            continue
    return []


def main():
    resp = urllib.request.urlopen("https://www.skills.sh", timeout=30)
    html = resp.read().decode("utf-8")
    skills = extract_initial_skills(html)
    print(f"RSC has {len(skills)} skills")
    print()

    # Show first 5 skill fields
    print("First 5 skills:")
    for s in skills[:5]:
        print(f"  source:   {s.get('source')}")
        print(f"  skillId:  {s.get('skillId')}")
        print(f"  name:     {s.get('name')}")
        print(f"  installs: {s.get('installs')}")
        print()

    # Show full field keys
    keys = set()
    for s in skills:
        keys.update(s.keys())
    print(f"All field keys: {keys}")
    print()

    # Source types
    from collections import Counter
    source_types = Counter()
    for s in skills:
        src = s.get("source", "")
        if "/" in src:
            source_types["github (owner/repo)"] += 1
        elif "." in src:
            source_types[f"domain: {src}"] += 1
        else:
            source_types[f"other: {src}"] += 1
    print("Source types:")
    for k, v in source_types.most_common():
        print(f"  {k}: {v}")
    print()

    # Check: does RSC source+skillId match sitemap URLs?
    resp2 = urllib.request.urlopen("https://www.skills.sh/sitemap-skills-1.xml", timeout=30)
    data = resp2.read().decode("utf-8")
    sitemap1 = set()
    for u in re.findall(r"<loc>(.*?)</loc>", data):
        path = u.replace("https://www.skills.sh/", "").rstrip("/")
        parts = path.split("/")
        if len(parts) >= 3:
            sitemap1.add(f"{parts[0]}/{parts[1]}/{parts[2]}")

    resp3 = urllib.request.urlopen("https://www.skills.sh/sitemap-skills-2.xml", timeout=30)
    data = resp3.read().decode("utf-8")
    sitemap2 = set()
    for u in re.findall(r"<loc>(.*?)</loc>", data):
        path = u.replace("https://www.skills.sh/", "").rstrip("/")
        parts = path.split("/")
        if len(parts) >= 3:
            sitemap2.add(f"{parts[0]}/{parts[1]}/{parts[2]}")

    all_sitemap = sitemap1 | sitemap2
    print(f"Sitemap total unique: {len(all_sitemap)}")
    print(f"Sitemap-1: {len(sitemap1)}, Sitemap-2: {len(sitemap2)}")

    rsc_in_sitemap = 0
    rsc_not_in_sitemap = []
    for s in skills:
        src = s.get("source", "")
        sid = s.get("skillId", "")
        if "/" not in src:
            rsc_not_in_sitemap.append(f"{src}/{sid} (non-github source)")
            continue
        key = f"{src}/{sid}"
        if key in all_sitemap:
            rsc_in_sitemap += 1
        else:
            rsc_not_in_sitemap.append(key)

    print(f"\nRSC skills in sitemap: {rsc_in_sitemap}/{len(skills)}")
    print(f"RSC skills NOT in sitemap: {len(rsc_not_in_sitemap)}")
    if rsc_not_in_sitemap:
        print("Examples not in sitemap:")
        for m in rsc_not_in_sitemap[:10]:
            print(f"  {m}")


if __name__ == "__main__":
    main()
