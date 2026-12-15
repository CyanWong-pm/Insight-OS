from copy import deepcopy
import json

from insight_os.app.daily_insights import _schema
from insight_os.app.daily_role_analysis import research_roles
from insight_os.app.store import AppStore


def test_editor_dispatches_distinct_source_packets_and_reuses_only_grounded_findings(tmp_path):
    store = AppStore(tmp_path)
    _schema(store)
    roles = [{"role": name, "question": "研究" + name, "source_ids": [ref]}
             for name,ref in [("方法","S1"), ("结果","S2"), ("背景","S3")]]
    report = {"title":"研究导读", "leader":"研究主编", "analyzers":deepcopy(roles),
              "sources":[{"id":f"S{i}", "excerpt":f"Document {i} gives source evidence."} for i in range(1,4)]}
    calls = []

    def model(prompt):
        packet = json.loads(prompt.splitlines()[-1])
        calls.append(packet["role"])
        source, = packet["sources"]
        if packet["role"] == "背景":
            return {"insufficient": True}
        return {"finding":"一条发现", "quote":source["excerpt"], "source_id":"S1"}

    research_roles(store,report,"model-A",model)
    assert sorted(calls) == sorted(role["role"] for role in roles)
    assert [role["analysis_state"] for role in report["analyzers"]] == ["ready","partial","insufficient"]
    assert report["analyzers"][0]["citation"]["source_id"] == "S1"
    report["analyzers"] = deepcopy(roles)
    research_roles(store,report,"model-A",model)
    assert len(calls) == 3
    assert report["analyzers"][0]["finding"] == "一条发现"
