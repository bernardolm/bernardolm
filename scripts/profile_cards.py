"""Gera os cards SVG do perfil a partir das APIs do GitHub e do WakaTime.

Variáveis de ambiente:
    GH_TOKEN        token do GitHub (classic, com repo e read:user)
    GH_USER         usuário do GitHub (padrão: dono do token)
    WAKATIME_TOKEN  token OAuth do WakaTime (opcional; sem ele o card do WakaTime não é gerado)
    OUTPUT_DIR      pasta de saída (padrão: metrics)
"""

from datetime import datetime, timezone
from html import escape
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import json
import math
import os
import re
import time

GITHUB_API = "https://api.github.com"
WAKATIME_API = "https://wakatime.com/api/v1"

WIDTH = 840
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

THEMES = {
    "dark": {
        "text": "#e6edf3",
        "muted": "#8b949e",
        "border": "#30363d",
        "track": "#21262d",
        "accent": "#58a6ff",
        "accent_soft": "#1f6feb",
    },
    "light": {
        "text": "#1f2328",
        "muted": "#59636e",
        "border": "#d1d9e0",
        "track": "#eff2f5",
        "accent": "#0969da",
        "accent_soft": "#54aeff",
    },
}

IGNORED_LANGUAGES = {"HTML", "CSS", "SCSS", "Makefile", "Dockerfile"}

FALLBACK_COLORS = ["#58a6ff", "#a371f7", "#f778ba", "#ffa657", "#3fb950", "#d29922", "#79c0ff", "#8b949e"]


# ---------------------------------------------------------------- formatação


def fmt_int(value: float) -> str:
    return f"{round(value):,}".replace(",", ".")


def fmt_compact(value: float) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f} mi".replace(".", ",")
    if value >= 10_000:
        return f"{value / 1_000:.0f} mil"
    return fmt_int(value)


def fmt_percent(value: float) -> str:
    return f"{value:.1f}%".replace(".", ",")


def fmt_hours(seconds: float) -> str:
    return f"{fmt_int(seconds / 3600)} h"


# ---------------------------------------------------------------------- APIs


def http_json(url: str, headers: dict, data: dict = None):
    body = json.dumps(data).encode() if data is not None else None
    request = Request(url, data=body, headers=headers)
    with urlopen(request, timeout=60) as response:
        status = response.status
        payload = response.read()
    return status, json.loads(payload) if payload else None


def github_headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "bernardolm-profile-cards",
    }


def github_graphql(token: str, query: str, variables: dict) -> dict:
    _, body = http_json(f"{GITHUB_API}/graphql", github_headers(token), {"query": query, "variables": variables})
    if body.get("errors"):
        raise RuntimeError(f"GitHub GraphQL error: {body['errors']}")
    return body["data"]


def github_rest(token: str, path: str, retries: int = 6):
    for attempt in range(retries):
        try:
            status, body = http_json(f"{GITHUB_API}{path}", github_headers(token))
        except HTTPError as error:
            if error.code in (204, 404, 409, 422):
                return None
            raise
        if status == 202:
            time.sleep(2 + attempt * 3)
            continue
        return body
    return None


def public_contributions(login: str, year: int):
    """Total de contribuições do ano como o perfil público mostra, incluindo as privadas."""
    url = f"https://github.com/users/{login}/contributions?from={year}-01-01&to={year}-12-31"
    request = Request(url, headers={"User-Agent": "bernardolm-profile-cards", "X-Requested-With": "XMLHttpRequest"})
    try:
        with urlopen(request, timeout=60) as response:
            page = response.read().decode()
    except (HTTPError, OSError):
        return None
    match = re.search(r"([\d,]+)\s+contributions?\s+in\s+" + str(year), page)
    return int(match.group(1).replace(",", "")) if match else None


REPOSITORIES_QUERY = """
query($login: String!, $cursor: String) {
  user(login: $login) {
    repositories(ownerAffiliations: OWNER, isFork: false, first: 100, after: $cursor) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        name
        stargazerCount
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name color } }
        }
      }
    }
  }
}
"""

USER_QUERY = """
query($login: String!) {
  user(login: $login) {
    createdAt
    followers { totalCount }
  }
}
"""

CONTRIBUTIONS_QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar { totalContributions }
      totalCommitContributions
      totalPullRequestContributions
      totalPullRequestReviewContributions
      totalIssueContributions
    }
  }
}
"""


def collect_github(token: str, login: str) -> dict:
    user = github_graphql(token, USER_QUERY, {"login": login})["user"]
    created_at = datetime.fromisoformat(user["createdAt"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)

    repositories = []
    cursor = None
    while True:
        page = github_graphql(token, REPOSITORIES_QUERY, {"login": login, "cursor": cursor})["user"]["repositories"]
        repositories += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    languages = {}
    for repository in repositories:
        for edge in repository["languages"]["edges"]:
            name = edge["node"]["name"]
            if name in IGNORED_LANGUAGES:
                continue
            entry = languages.setdefault(name, {"size": 0, "color": edge["node"]["color"]})
            entry["size"] += edge["size"]

    years = []
    totals = {"commits": 0, "pull_requests": 0, "reviews": 0, "issues": 0}
    for year in range(created_at.year, now.year + 1):
        collection = github_graphql(
            token,
            CONTRIBUTIONS_QUERY,
            {
                "login": login,
                "from": f"{year}-01-01T00:00:00Z",
                "to": f"{year}-12-31T23:59:59Z",
            },
        )["user"]["contributionsCollection"]
        public_total = public_contributions(login, year)
        if public_total is None:
            public_total = collection["contributionCalendar"]["totalContributions"]
        years.append((year, public_total))
        totals["commits"] += collection["totalCommitContributions"]
        totals["pull_requests"] += collection["totalPullRequestContributions"]
        totals["reviews"] += collection["totalPullRequestReviewContributions"]
        totals["issues"] += collection["totalIssueContributions"]

    additions = deletions = 0
    for repository in repositories:
        stats = github_rest(token, f"/repos/{login}/{repository['name']}/stats/contributors")
        for contributor in stats or []:
            if (contributor.get("author") or {}).get("login", "").lower() != login.lower():
                continue
            for week in contributor["weeks"]:
                additions += week["a"]
                deletions += week["d"]

    return {
        "since": created_at.year,
        "years_on_github": now.year - created_at.year,
        "followers": user["followers"]["totalCount"],
        "repositories": len(repositories),
        "stars": sum(r["stargazerCount"] for r in repositories),
        "contributions_by_year": years,
        "contributions": sum(total for _, total in years),
        "additions": additions,
        "deletions": deletions,
        "languages": languages,
        **totals,
    }


def collect_wakatime(token: str) -> dict:
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "bernardolm-profile-cards"}

    for attempt in range(6):
        status, body = http_json(f"{WAKATIME_API}/users/current/stats/last_30_days", headers)
        if status == 200 and body["data"].get("is_up_to_date", True) and body["data"].get("total_seconds") is not None:
            stats = body["data"]
            break
        time.sleep(5 + attempt * 5)
    else:
        raise RuntimeError("WakaTime stats are still being calculated, try again later")

    _, all_time = http_json(f"{WAKATIME_API}/users/current/all_time_since_today", headers)

    def top(items, limit=5):
        items = [item for item in (items or []) if item["name"] != "Other"]
        return [(item["name"], item["percent"], item["total_seconds"]) for item in items[:limit]]

    return {
        "all_time_seconds": all_time["data"]["total_seconds"],
        "since": all_time["data"]["range"]["start_date"][:4],
        "total_seconds": stats["total_seconds"],
        "daily_average": stats["daily_average"],
        "languages": top(stats.get("languages")),
        "editors": top(stats.get("editors")),
        "operating_systems": top(stats.get("operating_systems")),
    }


# ------------------------------------------------------------------ desenho


def readable_color(color: str, theme: dict) -> str:
    """Clareia cores muito escuras no tema escuro, para não sumirem no fundo."""
    if theme is not THEMES["dark"]:
        return color
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    luminance = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255
    if luminance >= 0.25:
        return color
    red, green, blue = (round(c + (255 - c) * 0.45) for c in (red, green, blue))
    return f"#{red:02x}{green:02x}{blue:02x}"


def text(x, y, content, *, size=12, color, weight=400, anchor="start"):
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" font-weight="{weight}" '
        f'fill="{color}" text-anchor="{anchor}">{escape(str(content))}</text>'
    )


def updated_at(y, theme):
    today = datetime.now(timezone.utc).strftime("%d/%m/%Y")
    return text(WIDTH, y, f"atualizado em {today}", size=12, color=theme["muted"], anchor="end")


def svg_document(height: int, body: list, title: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" font-family="{FONT}" role="img" aria-label="{escape(title)}">'
        f"<title>{escape(title)}</title>" + "".join(body) + "</svg>\n"
    )


def section_title(y, label, theme):
    return [
        text(0, y, label.upper(), size=13, color=theme["muted"], weight=600),
        f'<line x1="0" y1="{y + 10}" x2="{WIDTH}" y2="{y + 10}" stroke="{theme["border"]}" stroke-width="1"/>',
    ]


def stat_tiles(y, tiles, theme):
    body = []
    gap = 12
    width = (WIDTH - gap * (len(tiles) - 1)) / len(tiles)
    for index, (value, label) in enumerate(tiles):
        x = index * (width + gap)
        body.append(
            f'<rect x="{x:.1f}" y="{y}" width="{width:.1f}" height="90" rx="10" '
            f'fill="none" stroke="{theme["border"]}"/>'
        )
        body.append(text(x + 14, y + 42, value, size=30, color=theme["text"], weight=600))
        body.append(text(x + 14, y + 70, label, size=13, color=theme["muted"]))
    return body


def bar_chart(y, height, series, theme):
    body = []
    count = len(series)
    gap = 6
    bar_width = (WIDTH - gap * (count - 1)) / count
    peak = max((value for _, value in series), default=0) or 1
    chart_top = y + 20
    chart_bottom = y + height - 24
    for index, (label, value) in enumerate(series):
        x = index * (bar_width + gap)
        bar_height = max(2, (chart_bottom - chart_top) * math.sqrt(value / peak)) if value else 2
        color = theme["accent"] if value else theme["track"]
        body.append(
            f'<rect x="{x:.1f}" y="{chart_bottom - bar_height:.1f}" width="{bar_width:.1f}" '
            f'height="{bar_height:.1f}" rx="3" fill="{color}"/>'
        )
        if value:
            body.append(
                text(x + bar_width / 2, chart_bottom - bar_height - 6, fmt_compact(value),
                     size=12, color=theme["muted"], anchor="middle")
            )
        body.append(text(x + bar_width / 2, y + height - 2, label, size=12, color=theme["muted"], anchor="middle"))
    return body


def stacked_bar(y, items, theme):
    body = [f'<clipPath id="stack"><rect x="0" y="{y}" width="{WIDTH}" height="12" rx="6"/></clipPath>']
    x = 0
    for _, percent, color in items:
        width = WIDTH * percent / 100
        body.append(f'<rect clip-path="url(#stack)" x="{x:.1f}" y="{y}" width="{width:.1f}" height="12" fill="{color}"/>')
        x += width
    return body


def legend(y, items, theme, columns=4):
    body = []
    column_width = WIDTH / columns
    for index, (name, percent, color) in enumerate(items):
        x = (index % columns) * column_width
        row_y = y + (index // columns) * 30
        body.append(f'<circle cx="{x + 6}" cy="{row_y - 5}" r="6" fill="{color}"/>')
        body.append(text(x + 20, row_y, name, size=15, color=theme["text"], weight=500))
        body.append(text(x + column_width - 20, row_y, fmt_percent(percent), size=14, color=theme["muted"], anchor="end"))
    return body


def ranked_bars(x, y, width, items, theme):
    body = []
    for index, (name, percent, seconds) in enumerate(items):
        row_y = y + index * 40
        body.append(text(x, row_y, name, size=15, color=theme["text"], weight=500))
        body.append(text(x + width, row_y, fmt_hours(seconds), size=14, color=theme["muted"], anchor="end"))
        body.append(f'<rect x="{x}" y="{row_y + 9}" width="{width}" height="8" rx="4" fill="{theme["track"]}"/>')
        body.append(
            f'<rect x="{x}" y="{row_y + 9}" width="{max(4, width * percent / 100):.1f}" height="8" rx="4" '
            f'fill="{theme["accent"]}"/>'
        )
    return body


def render_github(data: dict, theme: dict) -> str:
    total_size = sum(entry["size"] for entry in data["languages"].values()) or 1
    ranked = sorted(data["languages"].items(), key=lambda item: item[1]["size"], reverse=True)[:8]
    languages = [
        (
            name,
            entry["size"] * 100 / total_size,
            readable_color(entry["color"] or FALLBACK_COLORS[index % len(FALLBACK_COLORS)], theme),
        )
        for index, (name, entry) in enumerate(ranked)
    ]

    body = stat_tiles(
        0,
        [
            (f"{data['years_on_github']} anos", f"no GitHub, desde {data['since']}"),
            (fmt_compact(data["contributions"]), "contribuições"),
            (fmt_compact(data["additions"]), "linhas adicionadas"),
            (fmt_int(data["repositories"]), "repositórios próprios"),
            (fmt_int(data["followers"]), "seguidores"),
        ],
        theme,
    )

    y = 134
    body += section_title(y, "Contribuições por ano", theme)
    body += bar_chart(y + 20, 200, [(f"’{year % 100:02d}", total) for year, total in data["contributions_by_year"]], theme)

    y += 20 + 200 + 44
    body += section_title(y, "Linguagens nos meus repositórios", theme)
    body += stacked_bar(y + 28, languages, theme)
    body += legend(y + 72, languages, theme)

    y += 72 + ((len(languages) - 1) // 4) * 30 + 34
    body.append(updated_at(y, theme))
    return svg_document(y + 6, body, "Atividade de Bernardo Loureiro no GitHub")


def render_wakatime(data: dict, theme: dict) -> str:
    body = stat_tiles(
        0,
        [
            (fmt_hours(data["all_time_seconds"]), f"de código desde {data['since']}"),
            (fmt_hours(data["total_seconds"]), "nos últimos 30 dias"),
            (f"{data['daily_average'] / 3600:.1f} h".replace(".", ","), "por dia, em média"),
        ],
        theme,
    )

    y = 134
    gap = 32
    column_width = (WIDTH - gap * 2) / 3
    columns = [
        ("Linguagens", data["languages"]),
        ("Editores e ferramentas", data["editors"]),
        ("Sistemas operacionais", data["operating_systems"]),
    ]
    for index, (label, items) in enumerate(columns):
        x = index * (column_width + gap)
        body.append(text(x, y, label.upper(), size=13, color=theme["muted"], weight=600))
        body.append(
            f'<line x1="{x:.1f}" y1="{y + 10}" x2="{x + column_width:.1f}" y2="{y + 10}" '
            f'stroke="{theme["border"]}" stroke-width="1"/>'
        )
        body += ranked_bars(round(x, 1), y + 38, round(column_width, 1), items, theme)

    rows = max(len(items) for _, items in columns) or 1
    y += 38 + (rows - 1) * 40 + 46
    body.append(updated_at(y, theme))
    return svg_document(y + 6, body, "Tempo de código de Bernardo Loureiro no WakaTime (últimos 30 dias)")


# --------------------------------------------------------------------- main


def write_cards(output_dir: str, name: str, render, data: dict):
    for theme_name, theme in THEMES.items():
        path = os.path.join(output_dir, f"{name}-{theme_name}.svg")
        with open(path, "w", encoding="utf-8") as file:
            file.write(render(data, theme))
        print(f"wrote {path}")


def main():
    output_dir = os.getenv("OUTPUT_DIR", "metrics")
    os.makedirs(output_dir, exist_ok=True)

    github_token = os.environ["GH_TOKEN"]
    login = os.getenv("GH_USER") or github_graphql(github_token, "query { viewer { login } }", {})["viewer"]["login"]
    write_cards(output_dir, "github", render_github, collect_github(github_token, login))

    wakatime_token = os.getenv("WAKATIME_TOKEN")
    if wakatime_token:
        write_cards(output_dir, "wakatime", render_wakatime, collect_wakatime(wakatime_token))
    else:
        print("WAKATIME_TOKEN not set, skipping WakaTime card")


if __name__ == "__main__":
    main()
