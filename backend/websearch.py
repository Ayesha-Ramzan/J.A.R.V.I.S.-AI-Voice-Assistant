"""
JARVIS WEB SEARCH.

Fetches real search results and has the language model summarise them, rather
than only opening a browser tab. That matters for a voice assistant: "search
Google for X" spoken aloud should come back as an answer you can listen to,
not a window you then have to read.

DuckDuckGo's HTML endpoint is used because it needs no API key and no account.
It is scraped, which means the markup can change — so parsing failures degrade
to "I could not read the results" and the browser still opens, rather than
taking the feature down.

Results are always summarised with sources named, and the summary is grounded
in the fetched snippets rather than the model's own memory, so the answer
reflects what is on the web now.
"""

import html
import re
import urllib.parse
from typing import Any, Dict, List, Optional

import requests

import platform_utils as pu

SEARCH_URL = "https://html.duckduckgo.com/html/"
LITE_URL = "https://lite.duckduckgo.com/lite/"

# A browser User-Agent is required; the default python-requests one is refused.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

MAX_RESULTS = 6


def _strip_html(fragment: str) -> str:
    """Turn a snippet of result markup into plain readable text."""
    text = re.sub(r"<[^>]+>", "", fragment or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _clean_url(raw: str) -> str:
    """
    Unwrap DuckDuckGo's redirect links.

    Results come back as /l/?uddg=<encoded real url>, which is useless to show
    or cite, so the real destination is pulled out.
    """
    raw = html.unescape(raw or "")
    if "uddg=" in raw:
        match = re.search(r"uddg=([^&]+)", raw)
        if match:
            return urllib.parse.unquote(match.group(1))
    if raw.startswith("//"):
        return "https:" + raw
    return raw


def _domain(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).netloc.replace("www.", "")
    except Exception:
        return ""


def fetch_results(query: str, limit: int = MAX_RESULTS) -> Dict[str, Any]:
    """Fetch search results for a query. No API key involved."""
    query = (query or "").strip()
    if not query:
        return pu.err("Tell me what to search for.")

    if not pu.is_online():
        return pu.offline_message("search the web")

    try:
        response = requests.post(
            SEARCH_URL,
            data={"q": query},
            headers=HEADERS,
            timeout=15,
        )
        response.raise_for_status()
        results = _parse(response.text, limit)

        # The lite endpoint has different markup and sometimes answers when
        # the main one returns a challenge page.
        if not results:
            fallback = requests.get(
                LITE_URL, params={"q": query}, headers=HEADERS, timeout=15
            )
            if fallback.status_code == 200:
                results = _parse_lite(fallback.text, limit)

    except requests.RequestException as e:
        return pu.err(f"I could not reach the search service: {e}")

    if not results:
        return {
            "status": "no_results",
            "query": query,
            "results": [],
            "message": f"I could not find any results for '{query}'.",
        }

    return {
        "status": "success",
        "query": query,
        "count": len(results),
        "results": results,
    }


def _parse(page: str, limit: int) -> List[Dict[str, str]]:
    """Parse the standard HTML results page."""
    titles = re.findall(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S
    )
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S)

    results: List[Dict[str, str]] = []
    for index, (url, title) in enumerate(titles[:limit]):
        clean_url = _clean_url(url)
        snippet = _strip_html(snippets[index]) if index < len(snippets) else ""
        clean_title = _strip_html(title)
        if not clean_title:
            continue
        results.append(
            {
                "title": clean_title,
                "url": clean_url,
                "source": _domain(clean_url),
                "snippet": snippet,
            }
        )
    return results


def _parse_lite(page: str, limit: int) -> List[Dict[str, str]]:
    """Parse the lite endpoint, whose markup is a plain table."""
    rows = re.findall(r'<a[^>]+class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
    snippets = re.findall(r'class="result-snippet"[^>]*>(.*?)</td>', page, re.S)

    results: List[Dict[str, str]] = []
    for index, (url, title) in enumerate(rows[:limit]):
        clean_url = _clean_url(url)
        clean_title = _strip_html(title)
        if not clean_title:
            continue
        results.append(
            {
                "title": clean_title,
                "url": clean_url,
                "source": _domain(clean_url),
                "snippet": _strip_html(snippets[index]) if index < len(snippets) else "",
            }
        )
    return results


def format_results(payload: Dict[str, Any]) -> str:
    """Plain listing of results, used when no model is available to summarise."""
    if payload.get("status") != "success":
        return payload.get("message", "The search failed.")

    lines = [f"Here is what I found for '{payload['query']}':"]
    for index, item in enumerate(payload["results"], 1):
        source = f" ({item['source']})" if item.get("source") else ""
        lines.append(f"{index}. {item['title']}{source}")
        if item.get("snippet"):
            lines.append(f"   {item['snippet'][:200]}")
    return "\n".join(lines)


def search_and_summarize(query: str, limit: int = MAX_RESULTS) -> Dict[str, Any]:
    """
    Search the web and answer the question from what came back.

    The summary is built only from the fetched snippets, and the prompt says so
    explicitly — the point of searching is to get current information, which is
    defeated if the model answers from memory instead.
    """
    payload = fetch_results(query, limit)
    if payload.get("status") != "success":
        return payload

    # Imported here rather than at module scope so a missing or misconfigured
    # LLM cannot stop plain search results from working.
    import llm

    context = "\n\n".join(
        f"[{i}] {r['title']} — {r['source']}\n{r['snippet']}"
        for i, r in enumerate(payload["results"], 1)
        if r.get("snippet")
    )

    if not context:
        payload["message"] = format_results(payload)
        return payload

    prompt = (
        f"Here are web search results for: \"{query}\"\n\n{context}\n\n"
        "Answer the question using only these results. Lead with the direct answer in "
        "one or two sentences, then add the most useful supporting detail. Name the "
        "source site when a specific claim comes from one. If the results disagree or "
        "do not actually answer it, say so plainly rather than filling the gap. This "
        "will be read aloud, so write plain prose — no markdown, no bullet points, no "
        "URLs read out character by character."
    )

    summary = llm.call_llm_api(prompt, [])

    payload["summary"] = summary
    payload["message"] = summary or format_results(payload)
    payload["sources"] = [
        {"title": r["title"], "url": r["url"], "source": r["source"]}
        for r in payload["results"]
    ]
    return payload
