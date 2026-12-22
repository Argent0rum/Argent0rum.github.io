"""Weekly health check of all public sites. Free: runs on GitHub, does not use Claude.

For every site it checks that
  1. the page opens, and the scripts, styles and pictures it loads from its own address open too;
  2. its data files can be read and are not older than allowed (veseliba.json);
  3. its automatic jobs are switched on, their last run did not fail, and they have run recently.

If something is wrong it opens ONE issue in this repository (GitHub e-mails the owner about it). While the
problem lasts the same issue is updated, and it is closed by itself once everything is fine again.

Try it without touching issues:  python scripts/veseliba.py --tikai-paradit
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

USER = "Argent0rum"
HOME_REPO = f"{USER}/{USER}.github.io"
ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
LABEL = "veselība"
NOW = datetime.now(timezone.utc)
UA = {"User-Agent": "Mozilla/5.0 (site health check; github.com/Argent0rum)"}
BAD = {"failure", "timed_out", "startup_failure", "action_required"}


def get(url, tries=3, wait=20, **kw):
    """GET with a few tries, so that one short hiccup does not raise an alarm."""
    last = None
    for n in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=40, **kw)
            if r.status_code < 500 and r.status_code != 429:
                return r
            last = f"HTTP {r.status_code}"
        except requests.RequestException as e:
            last = type(e).__name__
        if n < tries - 1:
            time.sleep(wait)
    raise RuntimeError(last)


def gh(method, path, **kw):
    headers = {"Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    r = requests.request(method, API + path, headers=headers, timeout=60, **kw)
    r.raise_for_status()
    return r.json() if r.content else None


def when(text):
    """Reads '2026-12-19 10:52 UTC', '2026-12-22T20:49:51Z' or '2026-12-01'."""
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d))?", str(text or ""))
    return datetime(*[int(x or 0) for x in m.groups()], tzinfo=timezone.utc) if m else None


def days(d):
    return (NOW - d).total_seconds() / 86400


def site_url(repo):
    if repo.get("homepage"):
        return repo["homepage"].rstrip("/") + "/"
    if repo["name"].lower() == f"{USER}.github.io".lower():
        return f"https://{USER.lower()}.github.io/"
    return f"https://{USER.lower()}.github.io/{repo['name']}/"


def own_files(html, base):
    """Scripts, styles and pictures that the page loads from its own address."""
    html = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    html = re.sub(r"(<script\b[^>]*>).*?</script>", r"\1", html, flags=re.S | re.I)  # not text inside scripts
    found = re.findall(r"<(?:script|img|link)\b[^>]*?\b(?:src|href)\s*=\s*[\"']([^\"'#]+)", html, flags=re.I)
    out = []
    for f in found:
        u = urljoin(base, f)
        if urlparse(u).netloc == urlparse(base).netloc and u.rstrip("/") != base.rstrip("/") and u not in out:
            out.append(u)
    return out[:40]


def check_page(url):
    try:
        r = get(url)
    except RuntimeError as e:
        return [f"lapa neatveras ({e})"]
    if r.status_code != 200:
        return [f"lapa neatveras (HTTP {r.status_code})"]
    if len(r.text) < 500 or "<title" not in r.text.lower():
        return ["lapa atveras, bet ir tukša vai nepilnīga"]
    bad = []
    for u in own_files(r.text, r.url):
        try:
            code = get(u, tries=2, wait=10, stream=True).status_code
            if code != 200:
                bad.append(f"neielādējas fails `{urlparse(u).path}` (HTTP {code})")
        except RuntimeError as e:
            bad.append(f"neielādējas fails `{urlparse(u).path}` ({e})")
    return bad


def check_data(url, spec):
    name = spec["fails"]
    try:
        r = get(urljoin(url, name))
        if r.status_code != 200:
            return [f"datu fails `{name}` nav pieejams (HTTP {r.status_code})"]
        data = r.json()
    except RuntimeError as e:
        return [f"datu fails `{name}` nav pieejams ({e})"]
    except ValueError:
        return [f"datu fails `{name}` ir bojāts (nav derīgs JSON)"]
    if not spec.get("lauks"):
        return []
    d = when(data.get(spec["lauks"]))
    if not d:
        return [f"datu failā `{name}` nav datuma `{spec['lauks']}`"]
    if days(d) > spec["dienas"]:
        return [f"dati nav atjaunoti {days(d):.0f} dienas (pēdējo reizi {d:%d.%m.%Y}; drīkst būt līdz {spec['dienas']})"]
    return []


def check_job(repo, file, limit):
    path = f"/repos/{USER}/{repo}/actions/workflows/{file}"
    link = f"https://github.com/{USER}/{repo}/actions/workflows/{file}"
    try:
        flow = gh("GET", path)
        runs = gh("GET", path + "/runs", params={"per_page": 30, "status": "completed"})["workflow_runs"]
    except requests.HTTPError as e:
        return [f"automātisko darbu `{file}` nevar pārbaudīt (HTTP {e.response.status_code})"]
    out = []
    if flow["state"] != "active":
        why = " — GitHub to izslēdza, jo 60 dienas nekas nebija mainīts" if flow["state"] == "disabled_inactivity" else ""
        out.append(f"automātiskais darbs [{flow['name']}]({link}) ir izslēgts{why}. Atver saiti un nospied **Enable workflow**")
    done = [r for r in runs if r["conclusion"] not in ("cancelled", "skipped")]  # a cancelled run says nothing
    if done and done[0]["conclusion"] in BAD:
        out.append(f"automātiskā darba [{flow['name']}]({done[0]['html_url']}) pēdējā izpilde neizdevās ({done[0]['created_at'][:10]})")
    good = next((r for r in done if r["conclusion"] == "success"), None)
    if limit and not out:
        if not good:
            if days(when(flow["created_at"])) > limit:
                out.append(f"automātiskais darbs [{flow['name']}]({link}) nav izdevies nevienu reizi")
        elif days(when(good["updated_at"])) > limit:
            out.append(f"automātiskais darbs [{flow['name']}]({link}) nav izpildīts {days(when(good['updated_at'])):.0f} dienas")
    return out


def check_all():
    cfg = json.loads((ROOT / "veseliba.json").read_text(encoding="utf-8"))["vietnes"]
    repos = json.loads((ROOT / "dati" / "repos.json").read_text(encoding="utf-8"))["repos"]
    results = []
    for repo in repos:
        if repo.get("fork") or not (repo.get("has_pages") or repo.get("homepage")):
            continue
        c, url = cfg.get(repo["name"], {}), site_url(repo)
        problems = check_page(url)
        for spec in c.get("dati", []):
            problems += check_data(url, spec)
        for file, limit in c.get("darbi", {}).items():
            problems += check_job(repo["name"], file, limit)
        results.append({"name": c.get("nosaukums", repo["name"]), "url": url, "problems": problems})
    return results


def report(results):
    bad = [r for r in results if r["problems"]]
    lines = [f"Iknedēļas pārbaude {NOW:%d.%m.%Y} atrada problēmas {len(bad)} no {len(results)} vietnēm.", ""]
    for r in bad:
        lines += [f"### [{r['name']}]({r['url']})", *[f"- {p}" for p in r["problems"]], ""]
    good = [r["name"] for r in results if not r["problems"]]
    if good:
        lines += ["**Kārtībā:** " + ", ".join(good), ""]
    lines += ["Šo ierakstu atjauno un aizver automātiska pārbaude. Ja vajag palīdzību, iedod šo tekstu Claude."]
    return "\n".join(lines)


def update_issue(results):
    bad = [r for r in results if r["problems"]]
    path = f"/repos/{HOME_REPO}/issues"
    mine = [i for i in gh("GET", path, params={"labels": LABEL, "state": "open"}) if "pull_request" not in i]
    if bad:
        title = "Problēma: " + ", ".join(r["name"] for r in bad)
        body = report(results)
        if not mine:
            i = gh("POST", path, json={"title": title, "body": body, "labels": [LABEL]})
            print("Atvērts jauns ieraksts:", i["html_url"])
        else:
            changed = mine[0]["title"] != title
            gh("PATCH", f"{path}/{mine[0]['number']}", json={"title": title, "body": body})
            if changed:  # a comment sends an e-mail; an edit does not
                gh("POST", f"{path}/{mine[0]['number']}/comments", json={"body": body})
            print("Atjaunots ieraksts:", mine[0]["html_url"])
    else:
        for i in mine:
            gh("POST", f"{path}/{i['number']}/comments", json={"body": f"Pārbaude {NOW:%d.%m.%Y}: viss atkal kārtībā."})
            gh("PATCH", f"{path}/{i['number']}", json={"state": "closed", "state_reason": "completed"})
            print("Aizvērts ieraksts:", i["html_url"])


def main():
    results = check_all()
    for r in results:
        text = "; ".join(r["problems"]) or "kārtībā"
        print(f"::{'warning' if r['problems'] else 'notice'} title={r['name']}::{text}")
    if "--tikai-paradit" in sys.argv:
        print("\n" + report(results))
    else:
        update_issue(results)


if __name__ == "__main__":
    main()
