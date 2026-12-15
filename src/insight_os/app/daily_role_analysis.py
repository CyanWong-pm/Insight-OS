"""Dispatch a domain editor's questions to researchers with separate source packets."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import logging
from threading import BoundedSemaphore
from time import time

from .daily_analyzers import clean
from .role_prompts import ANALYST_VERSION, analyst_instruction


VERSION = ANALYST_VERSION
_slots = BoundedSemaphore(3)


def research_roles(store, report, model_name, generate):
    by_id = {source["id"]: source for source in report["sources"]}

    def analyze(role):
        if role["role"] == "正文采集" and report.get("article_structure") and role.get("citation", {}).get("source_id") == "blog-structure":
            return
        sources = [by_id[ref] for ref in role["source_ids"] if ref in by_id][:4]
        if not sources:
            return
        packet = {"title": report["title"], "leader": report["leader"], "role": role["role"],
                  "question": role["question"], "sources": sources}
        if role.get("translated_samples"):
            packet["translated_samples"] = [sample for sample in role["translated_samples"]
                                            if sample["source_id"] in {s["id"] for s in sources}]
            packet["coverage"] = report.get("translation", {})
        prompt = analyst_instruction(role["role"]) + json.dumps(packet, ensure_ascii=False)
        key = sha256(json.dumps([VERSION, model_name, prompt], ensure_ascii=False).encode()).hexdigest()
        with store.connection(write=True) as db:
            row = db.execute("SELECT retry_at,payload FROM daily_domain_synthesis WHERE fingerprint=?", (key,)).fetchone()
            if row and row["payload"]:
                role.update(json.loads(row["payload"]))
                return
            if row and row["retry_at"] > time():
                role["analysis_state"] = "partial"
                return
            db.execute("INSERT OR REPLACE INTO daily_domain_synthesis VALUES(?,?,NULL)", (key, time()+900))
        try:
            with _slots:
                result = generate(prompt)
            if not isinstance(result, dict):
                raise ValueError("missing researcher output")
            if result.get("insufficient") is True:
                finding = {"analysis_state": "insufficient"}
            else:
                source_id = result.get("source_id")
                quote = clean(result.get("quote"))
                if not isinstance(source_id,str) or source_id not in {s["id"] for s in sources} or not isinstance(result.get("finding"),str):
                    raise ValueError("invalid research reference")
                body = result["finding"].strip()
                if not body or len(quote)<5 or quote not in by_id[source_id]["excerpt"]:
                    raise ValueError("finding lacks a supporting passage")
                finding = {"analysis_state":"ready", "finding":body[:650], "citation":{"source_id":source_id,"quote":quote}}
            role.update(finding)
            with store.connection(write=True) as db:
                db.execute("UPDATE daily_domain_synthesis SET payload=? WHERE fingerprint=?", (json.dumps(finding,ensure_ascii=False),key))
        except Exception as exc:
            role["analysis_state"] = "partial"
            logging.getLogger(__name__).warning("领域分析员 %s 暂未取得可核对的发现 (%s)", role["role"], type(exc).__name__)

    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="daily-analyzer") as pool:
        list(pool.map(analyze, report["analyzers"]))
