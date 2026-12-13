"""Web search through a remote MCP server (Model Context Protocol, streamable HTTP transport).

A small MCP client on purpose, so every protocol step is visible in Under the Hood:
  1. initialize                -> the server answers with its capabilities and an Mcp-Session-Id
  2. notifications/initialized -> the client confirms
  3. tools/list                -> the server's tools and their JSON input schemas
  4. tools/call                -> run the search tool, get its result content
Messages are JSON-RPC 2.0. A response is either plain JSON or a server-sent event stream.

Default server: Tavily's hosted MCP (https://mcp.tavily.com/mcp/), tool "tavily_search".
The API key goes in an Authorization header, never in the URL.
"""
import json
import re
import time
from urllib.parse import urlparse

import httpx

from app.config import settings

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "nadlan-copilot", "version": "1.0"}
TIMEOUT = 30
MAX_RESULTS = 5
MAX_CONTENT = 700
TOOLS_CACHE_SECONDS = 3600

_tools_cache: dict = {"at": 0.0, "tools": None}


class McpError(Exception):
    """Shown to the user (Hebrew)."""


def _client() -> httpx.Client:  # replaced in tests
    return httpx.Client(timeout=TIMEOUT)


def server_host() -> str:
    return urlparse(settings.web_mcp_url).netloc


def _parse(resp: httpx.Response, want_id: int) -> dict:
    """A JSON-RPC response from either a JSON body or an SSE stream."""
    ctype = resp.headers.get("content-type", "")
    messages = []
    if "text/event-stream" in ctype:
        for block in resp.text.split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
            if data:
                try:
                    messages.append(json.loads(data))
                except ValueError:
                    continue
    else:
        try:
            body = resp.json()
        except ValueError as e:
            raise McpError("תשובה לא צפויה משרת ה-MCP.") from e
        messages = body if isinstance(body, list) else [body]
    for m in messages:
        if isinstance(m, dict) and m.get("id") == want_id:
            if "error" in m:
                raise McpError(f"שרת ה-MCP החזיר שגיאה: {str(m['error'].get('message', m['error']))[:200]}")
            return m.get("result") or {}
    raise McpError("שרת ה-MCP לא החזיר תשובה לבקשה.")


class Session:
    def __init__(self, client: httpx.Client):
        self.c = client
        self.session_id = None
        self.next_id = 0
        self.log = []  # protocol steps for the trace

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "Authorization": f"Bearer {settings.web_mcp_key}", "MCP-Protocol-Version": PROTOCOL_VERSION}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        body = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}}
        t = time.perf_counter()
        try:
            r = self.c.post(settings.web_mcp_url, json=body, headers=self._headers())
        except httpx.HTTPError as e:
            raise McpError(f"לא הצלחתי להתחבר לשרת ה-MCP ({type(e).__name__}).") from e
        self.log.append({"method": method, "status": r.status_code, "ms": round((time.perf_counter() - t) * 1000, 1)})
        if r.status_code == 401:
            raise McpError("שרת ה-MCP דחה את המפתח (401). בדקו את WEB_MCP_KEY.")
        if r.status_code >= 400:
            raise McpError(f"שרת ה-MCP החזיר שגיאה {r.status_code}.")
        self.session_id = r.headers.get("mcp-session-id", self.session_id)
        return _parse(r, self.next_id)

    def notify(self, method: str) -> None:
        t = time.perf_counter()
        try:
            r = self.c.post(settings.web_mcp_url, json={"jsonrpc": "2.0", "method": method}, headers=self._headers())
            self.log.append({"method": method, "status": r.status_code, "ms": round((time.perf_counter() - t) * 1000, 1)})
        except httpx.HTTPError:
            pass  # a notification has no answer; the next request will fail clearly if something is wrong

    def open(self) -> dict:
        info = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                           "clientInfo": CLIENT_INFO})
        self.notify("notifications/initialized")
        return info

    def close(self) -> None:
        if self.session_id:
            try:
                self.c.delete(settings.web_mcp_url, headers=self._headers())
            except httpx.HTTPError:
                pass


def _tool_schema(session: Session) -> dict:
    cached = _tools_cache["tools"]
    if cached is None or time.time() - _tools_cache["at"] > TOOLS_CACHE_SECONDS:
        tools = session.request("tools/list").get("tools") or []
        cached = {t.get("name"): t for t in tools}
        _tools_cache.update(at=time.time(), tools=cached)
    tool = cached.get(settings.web_mcp_tool)
    if not tool:
        raise McpError(f"לשרת ה-MCP אין כלי בשם {settings.web_mcp_tool}.")
    return tool


def _arguments(tool: dict, query: str, domains: list[str] | None = None) -> dict:
    """Only arguments the tool's own input schema declares."""
    props = (tool.get("inputSchema") or {}).get("properties") or {}
    args = {"query": query}
    if domains and "include_domains" in props:
        args["include_domains"] = domains
    wanted = {"max_results": MAX_RESULTS, "search_depth": "basic", "topic": "general", "country": "israel",
              "include_raw_content": False, "include_images": False}
    for k, v in wanted.items():
        if k in props:
            enum = props[k].get("enum")
            if enum is None or v in enum:
                args[k] = v
    return args


def _results(call_result: dict) -> list[dict]:
    """Normalize a search result: JSON {results:[{url,title,content}]}, or text blocks with Title/URL/Content."""
    out = []
    structured = call_result.get("structuredContent")
    texts = [c.get("text", "") for c in call_result.get("content") or [] if c.get("type") == "text"]
    candidates = [structured] if isinstance(structured, dict) else []
    for t in texts:
        try:
            candidates.append(json.loads(t))
        except ValueError:
            pass
    for data in candidates:
        items = data.get("results") if isinstance(data, dict) else data if isinstance(data, list) else None
        for it in items or []:
            if isinstance(it, dict) and it.get("url"):
                out.append({"url": str(it["url"]), "title": str(it.get("title") or ""),
                            "content": str(it.get("content") or it.get("snippet") or "")})
        if out:
            return out
    for t in texts:  # text format
        for block in re.split(r"\n\s*\n(?=Title:)", t):
            url = re.search(r"URL:\s*(\S+)", block)
            if url:
                title = re.search(r"Title:\s*(.+)", block)
                content = re.search(r"Content:\s*(.+)", block, re.DOTALL)
                out.append({"url": url.group(1), "title": title.group(1).strip() if title else "",
                            "content": (content.group(1) if content else block).strip()})
    return out


# Real-estate sites asked first (Tavily's include_domains); an open search follows when they return too little.
PREFERRED_DOMAINS = ["madlan.co.il", "yad2.co.il", "nadlan.gov.il", "homeless.co.il", "onmap.co.il"]
MIN_PREFERRED = 2


def _call(s: "Session", args: dict) -> list[dict]:
    result = s.request("tools/call", {"name": settings.web_mcp_tool, "arguments": args})
    if result.get("isError"):
        msg = " ".join(c.get("text", "") for c in result.get("content") or [])[:200]
        raise McpError(f"כלי החיפוש החזיר שגיאה: {msg}")
    out = []
    for r in _results(result)[:MAX_RESULTS]:
        if urlparse(r["url"]).scheme in ("http", "https"):  # never pass javascript: or data: links to the UI
            r["content"] = re.sub(r"\s+", " ", r["content"]).strip()[:MAX_CONTENT]
            out.append(r)
    return out


def search(query: str) -> dict:
    """Run one web search through the MCP server. Returns results plus the protocol log."""
    if not settings.web_search_enabled:
        raise McpError("חיפוש באינטרנט לא מוגדר בשרת (WEB_MCP_KEY ריק).")
    with _client() as client:
        s = Session(client)
        try:
            init = s.open()
            tool = _tool_schema(s)
            args = _arguments(tool, query, PREFERRED_DOMAINS)
            results = _call(s, args)
            if "include_domains" in args and len(results) < MIN_PREFERRED:
                # Too little on the real-estate sites: one open search, and keep what the first one found.
                args = _arguments(tool, query)
                seen = {r["url"] for r in results}
                results += [r for r in _call(s, args) if r["url"] not in seen]
        finally:
            s.close()
    results = results[:MAX_RESULTS]
    server = init.get("serverInfo") or {}
    return {"results": results, "arguments": args, "protocol": s.log,
            "server": {"host": server_host(), "name": server.get("name"), "version": server.get("version"),
                       "protocol_version": init.get("protocolVersion"), "tool": settings.web_mcp_tool,
                       "tool_args": sorted(((tool.get("inputSchema") or {}).get("properties") or {}).keys())}}
