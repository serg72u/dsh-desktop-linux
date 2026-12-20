#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check whether an official DeepSeek Harness Linux desktop build exists.

Sources:
  * the public download page https://www.deepseek.com/harness/ (download links),
  * direct candidate download URLs under download.deepseek.com/desktop/,
  * official Electron update feed directories for linux-x64/linux-arm64,
  * official GitHub releases assets (deepseek-ai/deepseek-harness).

State is stored under ~/.local/state/dsh-desktop and only rewritten by this
tool. Exit status: 0 when no Linux build was found, 10 when one was found.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

PAGE_URL = "https://www.deepseek.com/harness/"
GITHUB_RELEASES_URL = "https://api.github.com/repos/deepseek-ai/deepseek-harness/releases?per_page=5"
CANDIDATE_URLS = [
    "https://download.deepseek.com/desktop/dsh-latest-linux-x64.AppImage",
    "https://download.deepseek.com/desktop/dsh-latest-linux-x64.tar.gz",
    "https://download.deepseek.com/desktop/dsh-latest-linux-x64.deb",
    "https://download.deepseek.com/desktop/dsh-latest-linux-x64.rpm",
    "https://download.deepseek.com/desktop/dsh-latest-linux-arm64.AppImage",
    "https://download.deepseek.com/dsh-desk/feeds/linux-x64/latest-linux.yml",
    "https://download.deepseek.com/dsh-desk/feeds/linux-x64/",
    "https://download.deepseek.com/dsh-desk/feeds/linux-arm64/latest-linux.yml",
    "https://download.deepseek.com/dsh-desk/feeds/linux-arm64/",
]
LINUX_HINTS = ("linux", "appimage", ".deb", ".rpm", "tar.gz")
USER_AGENT = "dsh-desktop-monitor/1.0 (+local)"
DEFAULT_STATE = Path.home() / ".local" / "state" / "dsh-desktop" / "official-linux-monitor.json"


def fetch_text(url: str, timeout: float) -> tuple[Optional[str], Optional[int], Optional[str]]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            charset = response.headers.get_content_charset() or "utf-8"
            return response.read().decode(charset, errors="replace"), status, None
    except urllib.error.HTTPError as exc:
        return None, exc.code, str(exc)
    except Exception as exc:
        return None, None, str(exc)


def probe_url(url: str, timeout: float) -> dict:
    result = {"url": url, "status": None, "available": False, "detail": ""}
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["status"] = getattr(response, "status", 200)
            result["available"] = 200 <= int(result["status"] or 0) < 300
            result["contentType"] = response.headers.get("Content-Type", "")
            result["contentLength"] = response.headers.get("Content-Length")
            result["lastModified"] = response.headers.get("Last-Modified")
            return result
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        if exc.code in (405, 501):
            request = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-0"}
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    result["status"] = getattr(response, "status", 200)
                    result["available"] = int(result["status"] or 0) in (200, 206)
                    result["contentType"] = response.headers.get("Content-Type", "")
                    result["contentLength"] = response.headers.get("Content-Length")
                    return result
            except Exception as retry_exc:
                result["detail"] = str(retry_exc)
                return result
        result["detail"] = str(exc)
        return result
    except Exception as exc:
        result["detail"] = str(exc)
        return result


def extract_links(page_html: str) -> list[str]:
    text = html.unescape(page_html or "")
    found = set()
    for match in re.finditer(r"https?://[^\s\"'<>\\]+", text):
        url = match.group(0).rstrip(").,;")
        if "download.deepseek.com/desktop/" in url or any(hint in url.lower() for hint in LINUX_HINTS):
            if "download.deepseek.com" in url or "github.com" in url or "deepseek.com" in url:
                found.add(url)
    return sorted(found)


def check_github(timeout: float) -> dict:
    result = {"url": GITHUB_RELEASES_URL, "ok": False, "releases": [], "linuxAssets": [], "error": None}
    request = urllib.request.Request(
        GITHUB_RELEASES_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            releases = json.load(response)
    except Exception as exc:
        result["error"] = str(exc)
        return result
    result["ok"] = True
    for release in releases if isinstance(releases, list) else []:
        tag = release.get("tag_name")
        assets = release.get("assets") or []
        names = [str(asset.get("name", "")) for asset in assets]
        result["releases"].append({"tag": tag, "publishedAt": release.get("published_at"), "assets": names})
        for asset in assets:
            name = str(asset.get("name", ""))
            if any(hint in name.lower() for hint in LINUX_HINTS):
                result["linuxAssets"].append(
                    {
                        "name": name,
                        "url": asset.get("browser_download_url"),
                        "size": asset.get("size"),
                        "release": tag,
                    }
                )
    return result


def notify(report: dict) -> None:
    lines = report.get("foundItems") or []
    body = "Обнаружена официальная Linux-сборка DeepSeek Harness:\n" + "\n".join(lines[:5])
    try:
        subprocess.run(
            ["notify-send", "-u", "normal", "DeepSeek Harness: Linux-сборка", body],
            timeout=5,
            check=False,
        )
    except Exception:
        pass


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Monitor official DeepSeek Harness Linux desktop availability")
    parser.add_argument("--state", default=str(DEFAULT_STATE))
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--json", action="store_true", help="print JSON report")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--notify", action="store_true", help="send a desktop notification when a Linux build is found")
    args = parser.parse_args(argv)
    state_path = Path(args.state).expanduser()
    previous = load_state(state_path)
    report: dict = {
        "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "pageUrl": PAGE_URL,
        "siteLinks": [],
        "linuxSiteLinks": [],
        "probes": [],
        "github": {},
        "found": False,
        "foundItems": [],
        "changed": False,
    }
    page, status, error = fetch_text(PAGE_URL, args.timeout)
    if page is not None:
        links = extract_links(page)
        report["siteLinks"] = links
        report["linuxSiteLinks"] = [
            link for link in links if any(hint in link.lower() for hint in LINUX_HINTS)
        ]
    else:
        report["pageError"] = f"status={status} {error or ''}".strip()
    for url in CANDIDATE_URLS:
        report["probes"].append(probe_url(url, args.timeout))
    github = check_github(args.timeout)
    report["github"] = github
    found_items: list[str] = []
    for link in report["linuxSiteLinks"]:
        found_items.append("site:" + link)
    for probe in report["probes"]:
        if probe.get("available"):
            found_items.append("probe:" + probe["url"])
    for asset in github.get("linuxAssets", []):
        found_items.append("github:" + str(asset.get("url")))
    report["foundItems"] = sorted(set(found_items))
    report["found"] = bool(report["foundItems"])
    report["changed"] = report["foundItems"] != previous.get("foundItems", [])
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(state_path)
    except OSError as exc:
        report["stateError"] = str(exc)
    if args.notify and report["found"] and report["changed"]:
        notify(report)
    if not args.quiet:
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        elif report["found"]:
            print("НАЙДЕНА официальная Linux-сборка DeepSeek Harness:")
            for item in report["foundItems"]:
                print(" -", item)
        else:
            print(
                "Официальная Linux-сборка пока не найдена; "
                f"проверено {len(report['probes'])} URL, ссылок на странице: {len(report['siteLinks'])}, "
                f"Linux-ассетов GitHub: {len(github.get('linuxAssets', []))}."
            )
            if report.get("pageError"):
                print("  страница:", report["pageError"])
    return 10 if report["found"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
