#!/usr/bin/env python3
"""Writes stats.json (contribution calendar and public pinned repositories, for the
website) and stats.svg (AGGREGATED numbers of the owner's account).

stats.json only needs what anyone can see, so GITHUB_TOKEN is enough. stats.svg
reads private repositories and is only rewritten when STATS_TOKEN is set.

This repository and its Action logs are public: never print or write a repository
name, not even inside an error message.
"""
import collections
import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.dom.minidom

LOGIN = "SodreDev"
OUT = "stats.svg"
ACTIVITY = "stats.json"
OWN_COMMIT = "stats: update numbers"  # the Action's own commit, not counted
# Markup, styles and packaging scripts are not programming languages here.
MARKUP = {"HTML", "CSS", "SCSS", "Less", "Go Template", "Dockerfile",
          "Inno Setup", "NSIS", "Batchfile", "Makefile"}
# Third-party or generated code that GitHub's linguist still counts. Do not add
# vendor/, node_modules/ or third_party/: linguist already leaves them out.
VENDORED = re.compile(r"(^|/)(miniaudio\.h|stb_\w+\.[hc])$|(^|/)(wl-protocols|generated|\.agents)/")
EXTENSIONS = {".c": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++", ".js": "JavaScript",
              ".mjs": "JavaScript", ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
              ".py": "Python", ".java": "Java", ".rs": "Rust", ".sh": "Shell"}
COLORS = ["#2ec4ff", "#3ad67f", "#f2c14e", "#ff7a85", "#b18cff", "#4fe0d0", "#5f6f82"]
REPO_FIELDS = "name owner{login} isPrivate isFork defaultBranchRef{name}"


def call(path, body=None):
    request = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + (os.environ.get("STATS_TOKEN") or os.environ["GITHUB_TOKEN"]),
                 "Accept": "application/vnd.github+json", "User-Agent": "profile-stats"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def graphql(query, **variables):
    answer = call("/graphql", {"query": query, "variables": variables})
    if answer.get("errors"):
        kinds = sorted({e.get("type", "ERROR") for e in answer["errors"]})
        raise RuntimeError("GraphQL error: " + ", ".join(kinds))
    return answer["data"]


def pages(field, arguments):
    cursor = None
    while True:
        query = ("query($c:String){viewer{%s(first:100,after:$c,%s){pageInfo{hasNextPage endCursor} "
                 "nodes{%s}}}}" % (field, arguments, REPO_FIELDS))
        page = graphql(query, c=cursor)["viewer"][field]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return
        cursor = page["pageInfo"]["endCursor"]


def commits(repo, author, since):
    query = """query($o:String!,$n:String!,$a:ID!,$s:GitTimestamp!,$c:String){repository(owner:$o,name:$n){
      defaultBranchRef{target{... on Commit{history(first:100,after:$c,since:$s,author:{id:$a}){
      pageInfo{hasNextPage endCursor} nodes{oid messageHeadline authoredDate}}}}}}}"""
    cursor = None
    while True:
        data = graphql(query, o=repo["owner"]["login"], n=repo["name"], a=author, s=since, c=cursor)
        history = data["repository"]["defaultBranchRef"]["target"]["history"]
        yield from history["nodes"]
        if not history["pageInfo"]["hasNextPage"]:
            return
        cursor = history["pageInfo"]["endCursor"]


def languages(repo):
    base = "/repos/%s/%s" % (repo["owner"]["login"], repo["name"])
    sizes = call(base + "/languages")
    if not sizes:
        return sizes
    branch = urllib.parse.quote(repo["defaultBranchRef"]["name"], safe="")
    for item in call(base + "/git/trees/%s?recursive=1" % branch)["tree"]:
        path = item["path"]
        if item["type"] != "blob" or not VENDORED.search(path):
            continue
        extension = os.path.splitext(path)[1]
        language = EXTENSIONS.get(extension)
        if extension == ".h":
            language = "C++" if "C++" in sizes else "C"
        if language in sizes:
            sizes[language] = max(0, sizes[language] - item["size"])
    return sizes


def activity():
    """What anyone can see on the profile: the calendar and the public pinned repos."""
    user = graphql(
        "query($l:String!){user(login:$l){id contributionsCollection{startedAt contributionCalendar{"
        "weeks{contributionDays{date contributionCount}}}} pinnedItems(first:6,types:REPOSITORY){"
        "nodes{... on Repository{name description url isPrivate primaryLanguage{name}}}}}}",
        l=LOGIN)["user"]
    collection = user["contributionsCollection"]
    since = collection["startedAt"]
    profile = {"owner": {"login": LOGIN}, "name": LOGIN}
    own = collections.Counter(c["authoredDate"][:10] for c in commits(profile, user["id"], since)
                              if c["messageHeadline"] == OWN_COMMIT)
    days = [{"data": d["date"], "contagem": max(0, d["contributionCount"] - own[d["date"]])}
            for week in collection["contributionCalendar"]["weeks"] for d in week["contributionDays"]]
    pinned = [{"nome": r["name"], "descricao": r["description"] or "",
               "linguagem": (r["primaryLanguage"] or {}).get("name", ""), "url": r["url"]}
              for r in user["pinnedItems"]["nodes"] if not r["isPrivate"]]
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    return user["id"], since, {"gerado_em": today, "total": sum(d["contagem"] for d in days),
                               "dias": days, "fixados": pinned}


def collect(author, since, contributions):
    if graphql("query{viewer{login}}")["viewer"]["login"] != LOGIN:
        raise RuntimeError("the token is not the owner's")
    owned = list(pages("repositories", "ownerAffiliations:[OWNER]"))
    others = list(pages("repositoriesContributedTo",
                        "contributionTypes:[COMMIT],includeUserRepositories:false"))
    if not any(r["isPrivate"] for r in owned):
        raise RuntimeError("the token cannot see private repositories")

    public, private = set(), set()
    sizes = {}
    for repo in owned + others:
        if repo["isFork"] or not repo["defaultBranchRef"]:
            continue
        for commit in commits(repo, author, since):
            if repo["name"].lower() != LOGIN.lower() or commit["messageHeadline"] != OWN_COMMIT:
                (private if repo["isPrivate"] else public).add(commit["oid"])
        if repo in owned:
            for language, size in languages(repo).items():
                if language not in MARKUP:
                    sizes[language] = sizes.get(language, 0) + size
    private -= public
    if not private:
        raise RuntimeError("the token cannot read private commits")
    numbers = {"contributions": contributions,
               "commits": len(public) + len(private), "private": len(private),
               "bytes": sum(sizes.values())}
    ranked = sorted(sizes.items(), key=lambda item: -item[1])
    top = [(name, size) for name, size in ranked[:6]]
    rest = sum(size for _, size in ranked[6:])
    if rest:
        top.append(("Other", rest))
    shares = [(name, "%.1f" % (100 * size / numbers["bytes"])) for name, size in top]
    return numbers, shares


def render(numbers, shares):
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    data = " ".join('data-%s="%d"' % item for item in numbers.items())
    listed = ",".join("%s:%s" % share for share in shares)
    out = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 250" width="1000" height="250" '
        'font-family="\'DejaVu Sans Mono\',\'Courier New\',monospace" %s data-languages="%s">' % (data, listed),
        "<title>Last 12 months: %(contributions)d contributions, %(commits)d commits</title>" % numbers,
        '<rect x="4" y="4" width="992" height="242" rx="14" fill="#0a0e15" stroke="#2ec4ff" stroke-width="1.4"/>',
        '<text x="40" y="36" font-size="14" fill="#3ad67f">$ <tspan fill="#cdd9e5">stats --last-12-months</tspan></text>']
    for x, key, label in ((40, "contributions", "contributions"), (380, "commits", "commits"),
                          (680, "private", "commits in private repos")):
        out.append('<text x="%d" y="90" font-size="40" font-weight="bold" fill="#eaf6ff">%s</text>'
                   % (x, format(numbers[key], ",")))
        out.append('<text x="%d" y="112" font-size="13" fill="#5f89ad">%s</text>' % (x, label))
    start = 40.0
    out.append('<clipPath id="bar"><rect x="40" y="134" width="920" height="14" rx="7"/></clipPath>'
               '<g clip-path="url(#bar)">')
    for index, (_, percent) in enumerate(shares):
        width = 920 * float(percent) / 100
        out.append('<rect x="%.1f" y="134" width="%.1f" height="14" fill="%s"/>' % (start, width + 0.5, COLORS[index]))
        start += width
    out.append("</g>")
    for index, (name, percent) in enumerate(shares):
        x, y = 40 + 232 * (index % 4), 176 + 22 * (index // 4)
        out.append('<circle cx="%d" cy="%d" r="5" fill="%s"/>' % (x + 5, y - 5, COLORS[index]))
        out.append('<text x="%d" y="%d" font-size="13" fill="#cdd9e5">%s %s%%</text>' % (x + 18, y, name, percent))
    out.append('<text x="40" y="230" font-size="11" fill="#5f89ad">commits on default branches · languages by bytes, '
               'without markup, vendored or generated files · updated %s</text>' % today)
    out.append("</svg>")
    return "\n".join(out) + "\n"


def previous():
    try:
        with open(OUT, encoding="utf-8") as file:
            root = xml.dom.minidom.parseString(file.read()).documentElement
    except FileNotFoundError:
        return {}, ""
    keys = ("contributions", "commits", "private", "bytes")
    old = {k: int(root.getAttribute("data-" + k) or 0) for k in keys}
    return old, root.getAttribute("data-languages")


def previous_activity():
    try:
        with open(ACTIVITY, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return {}


def check_drop(new, old):
    # A token that sees less than the last one must not replace complete numbers.
    if new < old * 0.6:
        raise RuntimeError("numbers dropped by more than 40%: check what the token can see")


def main():
    author, since, data = activity()
    before = previous_activity()
    check_drop(data["total"], before.get("total", 0))
    if before.get("fixados") and not data["fixados"]:
        raise RuntimeError("no pinned repository came back: keeping the current stats.json")
    svg = None
    if os.environ.get("STATS_TOKEN"):
        numbers, shares = collect(author, since, data["total"])
        old, old_languages = previous()
        for key, value in old.items():
            check_drop(numbers[key], value)
        if numbers != old or ",".join("%s:%s" % s for s in shares) != old_languages:
            svg = render(numbers, shares)
            xml.dom.minidom.parseString(svg)
    # Files are written only after everything was read and checked.
    changed = dict(data, gerado_em=None) != dict(before, gerado_em=None)
    if changed:
        with open(ACTIVITY, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, separators=(",", ":"))
            file.write("\n")
    if svg:
        with open(OUT, "w", encoding="utf-8") as file:
            file.write(svg)
    print("total=%d days=%d pinned=%d json=%s svg=%s" % (
        data["total"], len(data["dias"]), len(data["fixados"]),
        "written" if changed else "same", "written" if svg else "same"))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:  # our own messages: no repository names in them
        sys.exit("stats: %s" % error)
    except Exception as error:  # anything else could carry a URL with a repository name
        sys.exit("stats: %s %s" % (type(error).__name__, getattr(error, "code", "")))
