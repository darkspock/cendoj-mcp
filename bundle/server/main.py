"""CENDOJ MCP server: search Spanish jurisprudence at poderjudicial.es."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

# Make vendored dependencies importable when launched as a bundle.
_LIB = Path(__file__).resolve().parent / "lib"
if _LIB.is_dir():
    sys.path.insert(0, str(_LIB))

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

CHROME_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

BASE = "https://www.poderjudicial.es"
INDEX_URL = f"{BASE}/search/indexAN.jsp"
SEARCH_URL = f"{BASE}/search/search.action"

JURISDICCIONES = {"CIVIL", "PENAL", "CONTENCIOSO", "SOCIAL", "MILITAR", "ESPECIAL"}

mcp = FastMCP("cendoj-mcp")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(30.0, connect=10.0),
        headers={
            "User-Agent": CHROME_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
        },
    )


def _text(node: Any) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _parse_results(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")

    if soup.find(id="captchacontent"):
        return {
            "captcha_required": True,
            "total": 0,
            "results": [],
            "message": (
                "CENDOJ devolvio CAPTCHA. Reintenta mas tarde o resuelve el "
                "captcha en el navegador y reintenta."
            ),
        }

    total = 0
    total_node = soup.select_one(".resultswrapper b")
    if total_node:
        digits = "".join(ch for ch in _text(total_node) if ch.isdigit())
        if digits:
            total = int(digits)

    results: list[dict[str, Any]] = []
    for card in soup.select("div.searchresult.doc"):
        title_a = card.select_one("div.title a[data-roj], div.title a[href*='openDocument']")
        title = _text(title_a) if title_a else ""
        url = title_a.get("href", "") if title_a else ""
        roj = title_a.get("data-roj", "") if title_a else ""

        meta: dict[str, str] = {}
        for li in card.select("div.metadatos li"):
            txt = _text(li)
            if txt.startswith("ECLI:"):
                meta["ECLI"] = txt
            elif ":" in txt:
                key, _, value = txt.partition(":")
                meta[key.strip().rstrip(".")] = value.strip()
            else:
                bold = _text(li.find("b"))
                if bold:
                    meta.setdefault("Sala", bold)

        summary = _text(card.select_one("div.summary"))
        if summary.startswith("RESUMEN:"):
            summary = summary[len("RESUMEN:"):].strip()

        results.append(
            {
                "ref": card.get("data-ref", ""),
                "db": card.get("data-db", ""),
                "fecha_resolucion": card.get("data-fechares", ""),
                "title": title,
                "roj": roj,
                "ecli": meta.get("ECLI", ""),
                "sala": meta.get("Sala", ""),
                "resolucion": meta.get("Nº de Resolución") or meta.get("Nº de Resolución", ""),
                "municipio": meta.get("Municipio", ""),
                "ponente": meta.get("Ponente", ""),
                "recurso": meta.get("Nº Recurso") or meta.get("Nº Recurso", ""),
                "summary": summary,
                "url": url,
            }
        )

    return {"captcha_required": False, "total": total, "results": results}


@mcp.tool()
async def search_jurisprudencia(
    texto: str,
    jurisdiccion: str = "",
    pagina: int = 1,
    por_pagina: int = 10,
) -> dict[str, Any]:
    """Search CENDOJ jurisprudence.

    Args:
        texto: Free-text query (supports AND/OR/NOT).
        jurisdiccion: One of CIVIL, PENAL, CONTENCIOSO, SOCIAL, MILITAR, ESPECIAL.
        pagina: 1-indexed page number.
        por_pagina: Results per page (max 10 in practice).
    """
    pagina = max(1, int(pagina))
    por_pagina = max(1, min(int(por_pagina), 50))
    jur = jurisdiccion.strip().upper()
    if jur and jur not in JURISDICCIONES:
        return {
            "error": f"jurisdiccion invalida: {jurisdiccion!r}. "
            f"Valores: {sorted(JURISDICCIONES)}",
        }

    data = {
        "action": "query",
        "databasematch": "AN",
        "TEXT": texto,
        "start": str((pagina - 1) * por_pagina + 1),
        "recordsPerPage": str(por_pagina),
        "sort": "IN_FECHARESOLUCION:decreasing",
    }
    if jur:
        data["JURISDICCION"] = jur

    async with _client() as client:
        await client.get(INDEX_URL)
        resp = await client.post(
            SEARCH_URL,
            data=data,
            headers={
                "Referer": INDEX_URL,
                "Origin": BASE,
            },
        )
        resp.raise_for_status()
        parsed = _parse_results(resp.text)
        parsed["pagina"] = pagina
        parsed["por_pagina"] = por_pagina
        parsed["query"] = texto
        return parsed


@mcp.tool()
async def get_resolution(url: str) -> dict[str, Any]:
    """Fetch the full text of a resolution by its openDocument URL.

    Args:
        url: A poderjudicial.es openDocument URL returned by search_jurisprudencia.
    """
    if not url.startswith(BASE):
        return {"error": f"URL fuera de poderjudicial.es: {url}"}

    async with _client() as client:
        await client.get(INDEX_URL)
        resp = await client.get(url, headers={"Referer": INDEX_URL})
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        if soup.find(id="captchacontent"):
            return {"captcha_required": True, "url": url}

        body = soup.select_one("#documento, .documento, body")
        return {
            "url": url,
            "text": _text(body),
            "html_bytes": len(resp.content),
        }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
