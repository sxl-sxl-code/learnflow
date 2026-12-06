import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.evaluation.common import arguments, evaluation_settings
from app.evaluation.fixtures import ROOT
from app.evaluation.grounded import aggregate_metrics


@pytest.mark.parametrize("settings", [{"deepseek_api_key":"must-not-be-exported"}, {"workflow_checkpoint_url":"postgresql://production"}, {"database_url":"postgresql://production"}])
def test_cli_rejects_credentials_and_external_stores(tmp_path, monkeypatch, settings):
    config=tmp_path/"config.json";config.write_text(json.dumps({"settings":settings}))
    monkeypatch.setattr("sys.argv", ["eval", "--config", str(config), "--offline"])
    with pytest.raises(SystemExit): arguments("grounded_quiz","datasets/evaluation/grounded_quiz_v1.json")


def test_offline_settings_ignore_configured_remote_provider(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY","must-not-be-used")
    monkeypatch.setenv("WORKFLOW_CHECKPOINTER","postgres")
    args=SimpleNamespace(config_data={"settings":{"workflow_evidence_policy":"abstain"},"model":"fixed-model"},live_llm=False)
    settings=evaluation_settings(args,workflow_evidence_policy="legacy_fulltext")
    assert not settings.llm_configured
    assert settings.workflow_checkpointer=="memory"
    assert settings.workflow_evidence_policy=="abstain"
    assert settings.deepseek_model=="fixed-model"
    assert "must-not-be-used" not in json.dumps(args.effective_settings)


def test_saved_annotations_bind_to_answers_and_weight_denominators():
    spec=importlib.util.spec_from_file_location("saved_scoring",ROOT/"scripts/score_saved_quiz_annotations.py")
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    original=json.loads((ROOT/"backend/tests/fixtures/saved_quiz_annotations.json").read_text())
    # Two saved requests with unequal annotation counts distinguish micro from macro averages.
    cases=original
    labels={}
    for case in cases:
        for question in case["questions"]:
            labels[question["annotation_id"]]={"answer_sha256":question["answer_sha256"],"evidence_support":None,"reviewer":"independent-fixture-reviewer"}
    first=cases[0]["questions"][0]; labels[first["annotation_id"]]["evidence_support"]=True
    for question in cases[1]["questions"]:labels[question["annotation_id"]]["evidence_support"]=False
    module.apply_annotations(cases,labels)
    row=aggregate_metrics(cases)[0]
    assert row["evidence_support"]==.25
    assert row["evidence_support_denominator"]==4
    labels[first["annotation_id"]]["answer_sha256"]="different-answer"
    with pytest.raises(ValueError,match="hash mismatch"):module.apply_annotations(cases,labels)
