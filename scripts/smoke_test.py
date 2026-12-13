"""End-to-end smoke test against a running server.

Usage:
    python scripts/smoke_test.py                          # defaults to http://127.0.0.1:8000
    DCR_BASE=http://127.0.0.1:8000 python scripts/smoke_test.py

Walks the full job lifecycle:
  health -> demo job -> list -> detail -> preview raw/clean -> summary
  -> report.html -> report.xlsx -> clean.csv -> delete -> 404

Prints PASS/FAIL per step; exit code 0 when every step passes, 1 otherwise.
"""

from __future__ import annotations

import os
import sys

import httpx

BASE = os.environ.get("DCR_BASE", "http://127.0.0.1:8000").rstrip("/")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, info: str = "") -> bool:
    results.append((name, bool(ok), info))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  -- {info}" if info else ""))
    return bool(ok)


def finish() -> int:
    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n{passed}/{total} steps passed")
    return 0 if total and passed == total else 1


def main() -> int:
    print(f"Smoke test against {BASE}\n")
    with httpx.Client(base_url=BASE, timeout=60.0) as http:
        # 1. health
        try:
            r = http.get("/api/health")
            ok = r.status_code == 200 and r.json().get("status") == "ok"
            check("GET /api/health", ok, f"status={r.status_code} body={r.text[:120]}")
        except httpx.HTTPError as e:
            check("GET /api/health", False, f"{type(e).__name__}: {e}")
            return finish()

        # 2. create a demo job (runs the full pipeline)
        job_id = None
        try:
            r = http.post("/api/jobs/demo")
            body = r.json() if r.status_code == 200 else {}
            job = body.get("job", body) if isinstance(body, dict) else {}
            job_id = job.get("id") if isinstance(job, dict) else None
            check(
                "POST /api/jobs/demo",
                r.status_code == 200 and bool(job_id),
                f"http={r.status_code} id={job_id}",
            )
        except httpx.HTTPError as e:
            check("POST /api/jobs/demo", False, f"{type(e).__name__}: {e}")
        if not job_id:
            return finish()

        # 3. job shows up in the list
        try:
            r = http.get("/api/jobs")
            ids = [j.get("id") for j in r.json()] if r.status_code == 200 else []
            check("GET /api/jobs", r.status_code == 200 and job_id in ids,
                  f"http={r.status_code} jobs={len(ids) if ids else 0}")
        except httpx.HTTPError as e:
            check("GET /api/jobs", False, f"{type(e).__name__}: {e}")

        # 4. full job detail: counts + quality before/after + audit log
        try:
            r = http.get(f"/api/jobs/{job_id}")
            body = r.json() if r.status_code == 200 else {}
            q_after = body.get("quality_after_json") or {}
            ok = (
                r.status_code == 200
                and body.get("raw_count") is not None
                and isinstance(q_after, dict)
                and "overall" in q_after
                and isinstance(body.get("audit"), list)
            )
            check("GET /api/jobs/{id}", ok,
                  f"http={r.status_code} raw={body.get('raw_count')} "
                  f"clean={body.get('clean_count')} audit={len(body.get('audit') or [])} "
                  f"q_after={q_after.get('overall')}")
        except httpx.HTTPError as e:
            check("GET /api/jobs/{id}", False, f"{type(e).__name__}: {e}")

        # 5. previews: raw and clean
        for side in ("raw", "clean"):
            try:
                r = http.get(f"/api/jobs/{job_id}/preview", params={"side": side, "limit": 10})
                body = r.json() if r.status_code == 200 else {}
                ok = (
                    r.status_code == 200
                    and isinstance(body.get("columns"), list)
                    and len(body["columns"]) > 0
                    and body.get("total", 0) > 0
                    and isinstance(body.get("rows"), list)
                )
                check(f"GET /api/jobs/{{id}}/preview?side={side}", ok,
                      f"http={r.status_code} cols={len(body.get('columns') or [])} "
                      f"total={body.get('total')}")
            except httpx.HTTPError as e:
                check(f"GET /api/jobs/{{id}}/preview?side={side}", False,
                      f"{type(e).__name__}: {e}")

        # 6. summary JSON
        try:
            r = http.get(f"/api/jobs/{job_id}/summary")
            ok = r.status_code == 200 and isinstance(r.json(), dict)
            check("GET /api/jobs/{id}/summary", ok, f"http={r.status_code}")
        except httpx.HTTPError as e:
            check("GET /api/jobs/{id}/summary", False, f"{type(e).__name__}: {e}")

        # 7. HTML report
        try:
            r = http.get(f"/api/jobs/{job_id}/report.html")
            ctype = r.headers.get("content-type", "")
            ok = r.status_code == 200 and "html" in ctype.lower() and b"<html" in r.content.lower()
            check("GET /api/jobs/{id}/report.html", ok,
                  f"http={r.status_code} ctype={ctype} bytes={len(r.content)}")
        except httpx.HTTPError as e:
            check("GET /api/jobs/{id}/report.html", False, f"{type(e).__name__}: {e}")

        # 8. XLSX report (must be a zip container: PK magic)
        try:
            r = http.get(f"/api/jobs/{job_id}/report.xlsx")
            ok = r.status_code == 200 and r.content[:2] == b"PK"
            check("GET /api/jobs/{id}/report.xlsx", ok,
                  f"http={r.status_code} bytes={len(r.content)} magic={r.content[:2]!r}")
        except httpx.HTTPError as e:
            check("GET /api/jobs/{id}/report.xlsx", False, f"{type(e).__name__}: {e}")

        # 9. cleaned CSV
        try:
            r = http.get(f"/api/jobs/{job_id}/clean.csv")
            lines = r.text.strip().splitlines()
            ok = r.status_code == 200 and len(lines) >= 2
            check("GET /api/jobs/{id}/clean.csv", ok,
                  f"http={r.status_code} lines={len(lines)} header={lines[0][:60] if lines else ''!r}")
        except httpx.HTTPError as e:
            check("GET /api/jobs/{id}/clean.csv", False, f"{type(e).__name__}: {e}")

        # 10. delete, then detail must be 404
        try:
            r = http.delete(f"/api/jobs/{job_id}")
            check("DELETE /api/jobs/{id}", r.status_code == 200, f"http={r.status_code} body={r.text[:80]}")
            r2 = http.get(f"/api/jobs/{job_id}")
            check("GET /api/jobs/{id} after DELETE -> 404", r2.status_code == 404,
                  f"http={r2.status_code}")
        except httpx.HTTPError as e:
            check("DELETE /api/jobs/{id}", False, f"{type(e).__name__}: {e}")

    return finish()


if __name__ == "__main__":
    sys.exit(main())
