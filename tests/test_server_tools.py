"""Tests for easydeploy_ai_mcp.server (EDA MCP tools) and api_client helpers."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastmcp import Client

import easydeploy_ai_mcp.server as _eda_mod

BASE = "https://api.example.com/v1"
API_KEY = "test-key"


@pytest.fixture()
def eda_mcp_server():
    with patch.object(_eda_mod, "_BASE_URL", BASE), patch.object(_eda_mod, "_API_KEY", API_KEY):
        yield _eda_mod.mcp


class _FakeClock:
    """Stands in for the server module's ``asyncio``: sleeps advance a fake clock.

    Wait loops in the tools read ``asyncio.get_event_loop().time()`` and call
    ``asyncio.sleep``; patching the module attribute keeps real asyncio intact
    for FastMCP while the loops run instantly.
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def get_event_loop(self) -> "_FakeClock":
        return self

    async def sleep(self, seconds: float) -> None:
        if len(self.sleeps) >= 10_000:
            raise RuntimeError("wait loop never stopped; is the wait capped?")
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture()
def fake_clock():
    clock = _FakeClock()
    with patch.object(_eda_mod, "asyncio", clock):
        yield clock


@pytest.mark.asyncio
async def test_eda_mcp_registered_tools_match_manifest(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    names = {t.name for t in tools}
    assert names == _eda_mod.EDA_MCP_TOOL_NAMES
    assert len(names) == 30


_READ_TOOLS = {
    "get_started",
    "get_account_status",
    "list_projects",
    "get_project",
    "list_datasets",
    "get_dataset",
    "get_upload_status",
    "list_dataset_versions",
    "get_dataset_version",
    "get_model",
    "list_models",
    "list_model_versions",
    "list_model_aliases",
    "get_model_version",
    "get_model_report",
    "get_training_status",
    "get_prediction",
    "list_predictions",
}


# Writes that can overwrite fields of an existing record: the create-or-update
# tools given an id, update_dataset, a resubmitted training job (it retrains
# the model version in place), and set_model_alias (it moves an existing alias).
# Every other write only adds.
_DESTRUCTIVE_TOOLS = {
    "create_project",
    "update_dataset",
    "create_dataset_version",
    "create_model",
    "submit_training_job",
    "set_model_alias",
}

# The display titles hosts and the connector directory show.
_TITLES = {
    "get_started": "Read the EasyDeploy playbook",
    "get_account_status": "Get account status",
    "list_projects": "List projects",
    "get_project": "Get project",
    "create_project": "Create or update project",
    "list_datasets": "List datasets",
    "get_dataset": "Get dataset",
    "update_dataset": "Update dataset",
    "start_upload": "Start file upload",
    "upload_from_url": "Upload from share link",
    "get_upload_status": "Get upload status",
    "complete_upload": "Complete upload",
    "list_dataset_versions": "List dataset versions",
    "get_dataset_version": "Get dataset version",
    "create_dataset_version": "Create or update dataset version",
    "create_model": "Create or update model",
    "get_model": "Get model",
    "create_model_version": "Create model version",
    "list_models": "List models",
    "list_model_versions": "List model versions",
    "list_model_aliases": "List model aliases",
    "get_model_version": "Get model version",
    "get_model_report": "Get model report",
    "set_model_alias": "Set model alias",
    "submit_training_job": "Start model training",
    "get_training_status": "Get training status",
    "run_prediction": "Run prediction",
    "run_batch_prediction": "Run batch prediction",
    "get_prediction": "Get prediction",
    "list_predictions": "List predictions",
}


@pytest.mark.asyncio
async def test_eda_mcp_every_tool_meets_the_directory_rules(eda_mcp_server):
    """Connector directory: a title, a short name, and the read or destructive hint."""
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()

    assert {t.name: t.title for t in tools} == _TITLES
    for tool in tools:
        assert tool.title and tool.title.strip(), f"{tool.name} has no title"
        assert len(tool.name) <= 64, tool.name
        ann = tool.annotations
        assert ann is not None, f"{tool.name} has no annotations"
        # The same title in both places hosts may read it from.
        assert ann.title == tool.title, tool.name
        assert not (ann.readOnlyHint is True and ann.destructiveHint is True), tool.name
        if ann.readOnlyHint is True:
            continue
        assert ann.readOnlyHint is False, tool.name
        # Explicit on every write: the MCP default for an unset destructiveHint is true.
        assert ann.destructiveHint is not None, f"{tool.name} leaves destructiveHint unset"
        assert ann.destructiveHint is (tool.name in _DESTRUCTIVE_TOOLS), tool.name


@pytest.mark.asyncio
async def test_eda_mcp_every_tool_has_annotations(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    by_name = {t.name: t for t in tools}

    for tool in tools:
        ann = tool.annotations
        assert ann is not None, f"{tool.name} has no annotations"
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert getattr(ann, hint) is not None, f"{tool.name} is missing {hint}"

    destructive = {t.name for t in tools if t.annotations.destructiveHint}
    assert destructive == _DESTRUCTIVE_TOOLS

    read_only = {t.name for t in tools if t.annotations.readOnlyHint}
    assert read_only == _READ_TOOLS
    for name in _READ_TOOLS:
        assert by_name[name].annotations.idempotentHint is True, name

    writes = set(by_name) - _READ_TOOLS
    idempotent_writes = {n for n in writes if by_name[n].annotations.idempotentHint}
    assert idempotent_writes == {"update_dataset", "set_model_alias"}
    # Both make EasyDeploy fetch an external URL (start_upload via a host ``file``).
    open_world = {t.name for t in tools if t.annotations.openWorldHint}
    assert open_world == {"upload_from_url", "start_upload"}
    # Create-or-update tools PATCH when an id is passed; they are writes, not idempotent.
    for name in ("create_project", "create_model"):
        assert by_name[name].annotations.readOnlyHint is False
        assert by_name[name].annotations.idempotentHint is False
    # Annotations do not displace start_upload's file-parameter meta.
    assert by_name["start_upload"].meta["openai/fileParams"] == ["file"]


@pytest.mark.asyncio
async def test_eda_mcp_descriptions_drop_stale_host_notes(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    blob = " ".join(t.description or "" for t in tools)
    assert "stale server code" not in blob
    assert "does not appear in your MCP tool list" not in blob
    assert "26 tools" not in blob
    assert "used by the QA pipeline" not in blob
    ts = next(t for t in tools if t.name == "create_model_version").description
    assert "forward-chaining" in ts and "TimeSeriesSplit" in ts
    assert "metrics.crossValidation.strategy" in ts
    assert "time_series_split" in ts


@pytest.mark.asyncio
async def test_eda_mcp_get_account_status_calls_correct_endpoint(eda_mcp_server):
    account_payload = {
        "tier": "starter",
        "credits_remaining": 3,
        "credits_per_cycle": 5,
        "predictions_remaining": 999_000,
        "predictions_limit": 1_000_000,
        "endpoints_active": 0,
        "endpoints_limit": 1,
    }
    mock_fn = AsyncMock(return_value=account_payload)
    with patch("easydeploy_ai_mcp.server.api_client.get_account_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "get_account_status", {"customer_id": "cust_123"}
            )

    assert not result.is_error
    assert result.data["tier"] == "starter"
    mock_fn.assert_called_once()
    _args, _kwargs = mock_fn.call_args
    assert _args[0] == "cust_123"
    assert _kwargs["base_url"] == BASE
    assert _kwargs["api_key"] == API_KEY


@pytest.mark.asyncio
async def test_eda_mcp_list_projects_delegates_to_api_client(eda_mcp_server):
    projects_payload = [
        {"id": "proj-1", "name": "Demo", "description": None, "createdAt": "2025-01-01T00:00:00Z"},
    ]
    mock_fn = AsyncMock(return_value=projects_payload)
    with patch("easydeploy_ai_mcp.server.api_client.list_projects", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("list_projects", {})

    assert not result.is_error
    data = json.loads(result.content[0].text)
    assert data[0]["id"] == "proj-1"
    mock_fn.assert_called_once()
    _kwargs = mock_fn.call_args[1]
    assert _kwargs["base_url"] == BASE
    assert _kwargs["api_key"] == API_KEY
    assert _kwargs["caller_channel"] == "MCP_AGENT"


@pytest.mark.asyncio
async def test_eda_mcp_create_project_delegates_to_api_client(eda_mcp_server):
    payload = {"id": "proj-new", "name": "Alpha", "description": "desc", "createdAt": "2025-01-01T00:00:00Z"}
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.create_project", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "create_project", {"name": "Alpha", "description": "desc"}
            )

    assert not result.is_error
    assert result.data["id"] == "proj-new"
    mock_fn.assert_called_once()
    body = mock_fn.call_args[0][0]
    assert body["name"] == "Alpha"
    assert body["description"] == "desc"


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_delegates_to_presign(eda_mcp_server):
    presign = {
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-1",
        "datasetId": "ds-new",
    }
    mock_fn = AsyncMock(return_value=presign)
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {
                "filename": "train.csv",
                "project_id": "p1",
            })
    assert not result.is_error
    assert result.data["upload_request_id"] == "upreq-1"
    assert "gateway_curl_command" not in result.data
    assert "curl_command" in result.data
    mock_fn.assert_called_once()


@pytest.mark.asyncio
async def test_eda_mcp_complete_upload_delegates_to_client(eda_mcp_server):
    payload = {"dataset": {"id": "ds-1"}, "datasetVersion": {"id": "dv-1"}}
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.complete_dataset_upload", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("complete_upload", {
                "project_id": "p1",
                "name": "Churn",
                "upload_request_id": "upreq-1",
                "dataset_id": "ds-1",
            })
    assert not result.is_error
    mock_fn.assert_called_once()
    _args, _kwargs = mock_fn.call_args
    assert _args[0] == "p1"
    assert _args[1]["uploadRequestId"] == "upreq-1"
    assert _args[1]["datasetId"] == "ds-1"


@pytest.mark.asyncio
async def test_eda_mcp_list_dataset_versions_delegates(eda_mcp_server):
    payload = [{"id": "v1", "version": 1, "datasetId": "ds1", "projectId": "p1"}]
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.list_dataset_versions", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "list_dataset_versions",
                {"dataset_id": "ds1", "project_id": "p1"},
            )

    assert not result.is_error
    data = json.loads(result.content[0].text)
    assert data[0]["id"] == "v1"
    mock_fn.assert_called_once_with("ds1", "p1", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT")


@pytest.mark.asyncio
async def test_eda_mcp_create_model_version_delegates(eda_mcp_server):
    payload = {"id": "mv-1", "modelId": "m1", "version": 1, "status": "DRAFT"}
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.create_model_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "create_model_version",
                {
                    "project_id": "p1",
                    "model_id": "m1",
                    "dataset_version_id": "dv1",
                    "target_feature": "label",
                },
            )

    assert not result.is_error
    mock_fn.assert_called_once()
    body = mock_fn.call_args[0][2]
    assert body["datasetVersionId"] == "dv1"
    assert body["targetFeature"] == "label"


@pytest.mark.asyncio
async def test_eda_mcp_create_model_version_time_series(eda_mcp_server):
    payload = {"id": "mv-ts", "modelId": "m1", "version": 1, "status": "DRAFT"}
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.create_model_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "create_model_version",
                {
                    "project_id": "p1",
                    "model_id": "m1",
                    "dataset_version_id": "dv1",
                    "target_feature": "revenue",
                    "time_series_mode": True,
                    "time_column": "week",
                },
            )

    assert not result.is_error
    body = mock_fn.call_args[0][2]
    assert body["timeSeriesMode"] is True
    assert body["timeColumn"] == "week"


@pytest.mark.asyncio
async def test_eda_mcp_submit_training_job_accepts_dataset_version_id(eda_mcp_server):
    job_payload = {"jobId": "job_abc", "modelVersionId": "mv_xyz", "status": "SUBMITTED"}
    mock_fn = AsyncMock(return_value=job_payload)
    with patch("easydeploy_ai_mcp.server.api_client.submit_training_job", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("submit_training_job", {
                "model_version_id": "mv_xyz",
                "dataset_version_id": "ver_qa_001",
            })

    assert not result.is_error
    mock_fn.assert_called_once()
    body = mock_fn.call_args[0][0]
    assert body["modelVersionId"] == "mv_xyz"
    assert body["datasetVersionId"] == "ver_qa_001"
    assert "fileUrl" not in body


@pytest.mark.asyncio
async def test_eda_mcp_create_dataset_version_sets_type(eda_mcp_server):
    ver_payload = {"datasetVersion": {"id": "ver_clean_01"}, "id": "ver_clean_01"}
    mock_fn = AsyncMock(return_value=ver_payload)
    with patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "proj_1",
                "dataset_id": "ds_1",
                "version_type": "qa_cleaned",
                "file_url": "s3://my-bucket/path/clean.csv",
                "qa_metadata": {"source_version_id": "ver_raw_01"},
            })

    assert not result.is_error
    mock_fn.assert_called_once()
    _args, _kwargs = mock_fn.call_args
    assert _args[0] == "proj_1"
    assert _args[1] == "ds_1"
    body = _args[2]
    assert body["version_type"] == "qa_cleaned"
    assert _kwargs["base_url"] == BASE


_USER_KEY = "users/abc/projects/p/datasets/d/v1/f.csv"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "file_url",
    [f"s3://my-bucket/{_USER_KEY}", _USER_KEY, f"  {_USER_KEY}  "],
    ids=["s3-url", "bare-key", "bare-key-padded"],
)
async def test_eda_mcp_create_dataset_version_resolves_s3_key(eda_mcp_server, file_url):
    mock_fn = AsyncMock(return_value={"datasetVersion": {"id": "dv-1", "version": 1}})
    with patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "p", "dataset_id": "d",
                "version_type": "training", "file_url": file_url, "qa_metadata": {},
            })

    assert not result.is_error
    mock_fn.assert_called_once()
    assert mock_fn.call_args[0][2]["s3Key"] == _USER_KEY


_ORG_KEY = "projects/p/datasets/d/v1/f.csv"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "file_url",
    [f"s3://my-bucket/{_ORG_KEY}", _ORG_KEY],
    ids=["s3-url", "bare-key"],
)
async def test_eda_mcp_create_dataset_version_accepts_org_project_keys(eda_mcp_server, file_url):
    # Org projects keep dataset versions under projects/{projectId}/datasets/,
    # and that is the s3Key complete_upload returns there.
    mock_fn = AsyncMock(return_value={"datasetVersion": {"id": "dv-2", "version": 2}})
    with patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "p", "dataset_id": "d",
                "version_type": "training", "file_url": file_url, "qa_metadata": {},
            })

    assert not result.is_error
    assert mock_fn.call_args[0][2]["s3Key"] == _ORG_KEY


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "file_url",
    [
        "https://my-bucket.s3.amazonaws.com/users/abc/f.csv",
        "staging/upreq-1/raw",
        "my-bucket/users/abc/f.csv",
        "s3://my-bucket",
        "s3://my-bucket/",
        "orgs/o/projects/p/f.csv",
        "my-bucket/projects/p/datasets/d/f.csv",
    ],
)
async def test_eda_mcp_create_dataset_version_rejects_other_file_urls(eda_mcp_server, file_url):
    mock_fn = AsyncMock()
    with patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "p", "dataset_id": "d",
                "version_type": "training", "file_url": file_url, "qa_metadata": {},
            }, raise_on_error=False)

    assert result.is_error
    text = result.content[0].text
    assert "s3://" in text
    assert "complete_upload returns as datasetVersion.s3Key" in text
    assert "get_dataset_version returns as s3Key" in text
    mock_fn.assert_not_called()


@pytest.mark.asyncio
async def test_eda_mcp_create_dataset_version_requires_file_url(eda_mcp_server):
    mock_fn = AsyncMock()
    with patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "p", "dataset_id": "d",
                "version_type": "training", "file_url": "   ", "qa_metadata": {},
            }, raise_on_error=False)

    assert result.is_error
    assert "file_url are required" in result.content[0].text
    mock_fn.assert_not_called()


@pytest.mark.asyncio
async def test_eda_mcp_get_prediction_sanitizes_response(eda_mcp_server):
    payload = {
        "id": "pred_1",
        "status": "COMPLETED",
        "type": "ADHOC",
        "projectId": "proj_1",
        "modelVersionId": "mv_1",
        "output": {"prediction": "yes", "probability": 0.91},
        "outputDataPath": "s3://secret-bucket/path.csv",
        "adhocInput": '{"big": "input"}',
        "adhocOutput": '{"internal": true}',
        "owner": "user_123",
        "ownerId": "user_123",
        "createdBy": "user_123",
    }
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.get_prediction", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_prediction", {"prediction_id": "pred_1"})

    assert not result.is_error
    data = result.data
    assert data["id"] == "pred_1"
    assert data["output"]["probability"] == 0.91
    assert "outputDataPath" not in data
    assert "adhocInput" not in data
    assert "adhocOutput" not in data
    assert "owner" not in data
    assert "ownerId" not in data
    assert "createdBy" not in data
    mock_fn.assert_called_once()


@pytest.mark.asyncio
async def test_eda_mcp_get_prediction_batch_flags_output_available(eda_mcp_server):
    payload = {
        "id": "pred_b1",
        "status": "COMPLETED",
        "type": "BATCH",
        "outputDataPath": "s3://bucket/out.csv",
    }
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.get_prediction", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_prediction", {"prediction_id": "pred_b1"})

    assert not result.is_error
    assert result.data["batch_output_available"] is True
    assert "outputDataPath" not in result.data


@pytest.mark.asyncio
async def test_eda_mcp_list_predictions_sanitizes_responses(eda_mcp_server):
    payload = [
        {"id": "pred_1", "status": "PENDING", "inputDataPath": "s3://bucket/in.csv", "owner": "u1"},
    ]
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.list_predictions", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("list_predictions", {"project_id": "proj_1"})

    assert not result.is_error
    data = json.loads(result.content[0].text)
    assert data[0]["id"] == "pred_1"
    assert "inputDataPath" not in data[0]
    assert "owner" not in data[0]


@pytest.mark.asyncio
async def test_eda_mcp_get_batch_prediction_download_url_returns_url(eda_mcp_server):
    download_meta = {
        "gatewayDownloadUrl": "https://api.example.com/v1/predictions/download?downloadToken=tok",
        "expiresInSeconds": 900,
    }
    mock_meta = AsyncMock(return_value=download_meta)
    mock_get = AsyncMock(return_value={"id": "pred_1", "status": "COMPLETED", "downloadReady": True})
    with patch("easydeploy_ai_mcp.server.api_client.get_prediction", mock_get), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction_download", mock_meta):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_prediction", {
                "prediction_id": "pred_1",
            })

    assert not result.is_error
    assert result.data["download_url"] == "https://api.example.com/v1/predictions/download"
    assert "curl_command" in result.data
    assert "X-Download-Token: tok" in result.data["curl_command"]
    assert "downloadToken=tok" not in result.data["curl_command"]
    mock_meta.assert_called_once_with("pred_1", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT")


@pytest.mark.asyncio
async def test_eda_mcp_run_prediction_waits_and_returns_sanitized_result(eda_mcp_server, fake_clock):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    get_mock = AsyncMock(side_effect=[
        {"id": "pred_1", "status": "PENDING"},
        {
            "id": "pred_1", "status": "COMPLETED",
            "output": {"label": "churned", "probability": 0.82},
            "outputDataPath": "s3://bucket/out.csv",
            "owner": "u1",
        },
    ])

    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_prediction", {
                "project_id": "proj_1",
                "model_version_id": "mv_1",
                "target_feature": "churned",
                "input_data": {"arr": 1000},
                "wait_for_result": True,
                "poll_interval_seconds": 0.01,
                "max_wait_seconds": 2,
            })

    assert not result.is_error
    assert result.data["id"] == "pred_1"
    assert result.data["status"] == "COMPLETED"
    assert result.data["output"]["label"] == "churned"
    assert "outputDataPath" not in result.data
    assert "owner" not in result.data
    assert submit_mock.call_count == 1


@pytest.mark.asyncio
async def test_eda_mcp_run_prediction_no_wait_returns_prediction_id(eda_mcp_server):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_prediction", {
                "project_id": "proj_1",
                "model_version_id": "mv_1",
                "target_feature": "churned",
                "input_data": {"arr": 1000},
                "wait_for_result": False,
            })

    assert not result.is_error
    assert result.data["prediction_id"] == "pred_1"
    assert result.data["status"] == "PENDING"


@pytest.mark.asyncio
async def test_eda_mcp_run_batch_prediction_no_s3_params_needed(eda_mcp_server):
    submit_mock = AsyncMock(return_value={"id": "pred_batch_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_batch_prediction", {
                "project_id": "proj_1",
                "model_version_id": "mv_1",
                "target_feature": "churned",
                "dataset_version_id": "dsv_1",
                "wait_for_result": False,
            })

    assert not result.is_error
    assert result.data["prediction_id"] == "pred_batch_1"
    assert result.data["status"] == "PENDING"
    submit_mock.assert_called_once()
    body = submit_mock.call_args[0][0]
    assert body["projectId"] == "proj_1"
    assert body["datasetVersionId"] == "dsv_1"
    assert "inputDataPath" not in body
    assert "outputDataPath" not in body


@pytest.mark.asyncio
async def test_eda_mcp_run_batch_prediction_waits_and_sanitizes(eda_mcp_server, fake_clock):
    submit_mock = AsyncMock(return_value={"id": "pred_batch_1", "status": "PENDING"})
    get_mock = AsyncMock(side_effect=[
        {"id": "pred_batch_1", "status": "PENDING"},
        {
            "id": "pred_batch_1", "status": "COMPLETED",
            "type": "BATCH",
            "outputDataPath": "s3://bucket/out.csv",
            "owner": "u1",
        },
    ])
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_batch_prediction", {
                "project_id": "proj_1",
                "model_version_id": "mv_1",
                "target_feature": "churned",
                "dataset_version_id": "dsv_1",
                "wait_for_result": True,
                "poll_interval_seconds": 0.01,
                "max_wait_seconds": 2,
            })

    assert not result.is_error
    assert result.data["id"] == "pred_batch_1"
    assert result.data["status"] == "COMPLETED"
    assert result.data["batch_output_available"] is True
    assert "outputDataPath" not in result.data
    assert "owner" not in result.data


# ── Class probabilities and labels ───────────────────────────────────────────
#
# A completed classifier prediction carries ``probabilities`` (ad-hoc: one
# object per entry of ``output``, keyed like the batch CSV columns) and
# ``classLabels`` (ad-hoc and batch: the label behind each probability_<class>).

_ADHOC_CLASSIFIED = {
    "id": "pred_1", "status": "COMPLETED", "type": "ADHOC", "projectId": "proj_1",
    "output": ["M"],
    "probabilities": [{"probability_0": 0.0759, "probability_1": 0.9241}],
    "classLabels": {"0": "B", "1": "M"},
    "adhocProbabilities": "[[0.0759, 0.9241]]",
    "adhocOutput": '["M"]',
}


def test_sanitize_prediction_keeps_probabilities_and_class_labels():
    out = _eda_mod._sanitize_prediction(dict(_ADHOC_CLASSIFIED))
    assert out["probabilities"] == [{"probability_0": 0.0759, "probability_1": 0.9241}]
    assert out["classLabels"] == {"0": "B", "1": "M"}
    assert out["output"] == ["M"]
    # Only the names the API returns pass; stored raw fields do not.
    assert "adhocProbabilities" not in out and "adhocOutput" not in out


@pytest.mark.asyncio
async def test_run_prediction_returns_probabilities_and_class_labels(eda_mcp_server, fake_clock):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    get_mock = AsyncMock(return_value=dict(_ADHOC_CLASSIFIED))
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_prediction", {
                "model_version_id": "mv_1", "input_data": {"radius_mean": 17.99},
            })

    assert not result.is_error
    assert result.data["output"] == ["M"]
    assert result.data["probabilities"] == [{"probability_0": 0.0759, "probability_1": 0.9241}]
    assert result.data["classLabels"] == {"0": "B", "1": "M"}
    assert "adhocProbabilities" not in result.data


@pytest.mark.asyncio
async def test_batch_prediction_returns_class_labels(eda_mcp_server):
    payload = {
        "id": "pred_b1", "status": "COMPLETED", "type": "BATCH",
        "outputDataPath": "s3://bucket/out.csv",
        "classLabels": {"0": "high", "1": "low", "2": "medium"},
    }
    with patch("easydeploy_ai_mcp.server.api_client.get_prediction", AsyncMock(return_value=payload)), \
         patch("easydeploy_ai_mcp.server.api_client.list_predictions",
               AsyncMock(return_value=[dict(payload)])):
        async with Client(eda_mcp_server) as client:
            got = await client.call_tool("get_prediction", {"prediction_id": "pred_b1"})
            listed = await client.call_tool("list_predictions", {"project_id": "proj_1"})
    for data in (got.data, json.loads(listed.content[0].text)[0]):
        assert data["classLabels"] == {"0": "high", "1": "low", "2": "medium"}
        assert data["batch_output_available"] is True
        assert "outputDataPath" not in data


@pytest.mark.asyncio
async def test_predictions_without_the_new_fields_still_work(eda_mcp_server, fake_clock):
    """Regressors, and any API that does not send the fields yet, return neither."""
    regression = {"id": "pred_1", "status": "COMPLETED", "type": "ADHOC", "output": [412.5]}
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction",
               AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction",
               AsyncMock(return_value=dict(regression))), \
         patch("easydeploy_ai_mcp.server.api_client.list_predictions",
               AsyncMock(return_value=[dict(regression)])):
        async with Client(eda_mcp_server) as client:
            ran = await client.call_tool("run_prediction", {
                "model_version_id": "mv_1", "input_data": {"sqft": 900},
            })
            got = await client.call_tool("get_prediction", {"prediction_id": "pred_1"})
            listed = await client.call_tool("list_predictions", {})

    for data in (ran.data, got.data, json.loads(listed.content[0].text)[0]):
        assert data["output"] == [412.5]
        assert "probabilities" not in data and "classLabels" not in data


@pytest.mark.asyncio
async def test_prediction_descriptions_explain_probabilities_and_class_labels(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    desc = {t.name: " ".join((t.description or "").split()) for t in tools}

    rp = desc["run_prediction"]
    assert "returns no probability" not in rp
    assert '``{"probability_<class>": p}`` object per entry of ``output``' in rp
    assert "``classLabels``" in rp and '``{"0": "B", "1": "M"}``' in rp and '``{"0": 0, "1": 1}``' in rp
    assert "applies to the probability, not to ``output``" in rp
    assert "Regressors return neither" in rp
    rb = desc["run_batch_prediction"]
    assert "probability_<class>" in rb
    assert "``classLabels``, from ``get_prediction``, maps each index to its label" in rb
    gp = desc["get_prediction"]
    assert "``probabilities`` has each row's ``probability_<class>`` values" in gp
    assert "Classifiers, ad-hoc and batch, also return ``classLabels``" in gp
    assert "predictions completed before these fields existed return neither" in gp


def test_guide_explains_probabilities():
    predict = _guide.read_section("predict")
    validate = _guide.read_section("validate")
    # The API returns the fields for every classifier prediction, so the playbook
    # states them plainly and no longer sends single records to batch scoring.
    assert "returns no probability" not in predict
    assert "A classifier's result also has `probabilities`" in predict
    assert "one record is enough for a decision on a threshold you chose" in predict
    assert "usually" not in predict and "has no `probabilities`" not in predict
    assert "a `run_prediction` result has the same key in `probabilities`" in predict
    assert "`classLabels` says which label `probability_1` stands for" in predict
    assert "`classLabels` in the `get_prediction` result names each number's label." in validate
    assert "without it" not in validate
    assert _guide.GUIDE_RELEASE["guide_version"] == "1.9"


@pytest.mark.asyncio
async def test_eda_mcp_patch_dataset_version_updates_qa_status(eda_mcp_server):
    ver_payload = {"id": "ver_raw_01", "qa_status": "ready", "version_type": "raw"}
    mock_fn = AsyncMock(return_value=ver_payload)
    with patch("easydeploy_ai_mcp.server.api_client.patch_dataset_version", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("create_dataset_version", {
                "project_id": "proj_1",
                "dataset_id": "ds_1",
                "version_id": "ver_raw_01",
                "qa_status": "ready",
            })

    assert not result.is_error
    mock_fn.assert_called_once()
    _args, _kwargs = mock_fn.call_args
    assert _args[0] == "proj_1"
    assert _args[1] == "ds_1"
    assert _args[2] == "ver_raw_01"
    assert _args[3] == {"qa_status": "ready"}
    assert _kwargs["base_url"] == BASE


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_returns_gateway_curl_command(eda_mcp_server):
    presign = {
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-1",
        "datasetId": "ds-new",
    }
    mock_fn = AsyncMock(return_value=presign)
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {
                "filename": "data.csv",
                "project_id": "p1",
            })
    assert not result.is_error
    data = result.data

    assert "curl_command" in data
    assert "Authorization" not in data["curl_command"]
    assert "X-S3-Key" not in data["curl_command"]
    assert "FILE_PATH" in data["curl_command"]
    assert "X-Upload-Token: tok" in data["curl_command"]
    assert "uploadToken=tok" not in data["curl_command"]

    assert data["upload_request_id"] == "upreq-1"
    assert "s3Key" not in data
    assert "bucket" not in data
    assert "fileUrl" not in data
    assert "gatewayUploadUrl" not in data
    assert "uploadUrl" not in data

    assert "next_steps" in data
    assert "complete_upload" in data["next_steps"]


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_next_steps_is_the_runbook(eda_mcp_server):
    presign = {
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-1",
        "datasetId": "ds-new",
        "channels": {
            "gateway": {
                "method": "PUT",
                "url": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
                "maxBytes": 6_291_456,
                "header": "X-Upload-Token",
            },
            "fromUrl": {"method": "POST", "url": "https://api.example.com/v1/uploads/from-url"},
            "status": {"method": "GET", "url": "https://api.example.com/v1/uploads/upreq-1"},
        },
        "fallback": "Hand the file to the user and send them to the model builder.",
    }
    mock_fn = AsyncMock(return_value=presign)
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {
                "filename": "train.csv",
                "project_id": "p1",
            })

    assert not result.is_error
    data = result.data
    assert "curl_command" in data
    steps = data["next_steps"]
    assert "413" in steps
    assert "upload_from_url" in steps
    assert "get_upload_status" in steps
    # The runbook defers to the API's stage-aware fallback; the public URL is only an example.
    assert "fallback string in this start_upload result" in steps
    assert "for example https://www.easydeploy.ai/model-builder" in steps
    assert "list_datasets" in steps
    assert "complete_upload" in steps

    # Channels pass through with the gateway token stripped; no secrets or keys leak.
    assert data["channels"]["fromUrl"]["url"].endswith("/uploads/from-url")
    assert data["channels"]["status"]["url"].endswith("/uploads/upreq-1")
    assert "uploadToken" not in data["channels"]["gateway"]["url"]
    assert data["fallback"] == presign["fallback"]

    blob = json.dumps(data)
    assert "uploadToken=tok" not in blob
    assert "s3Key" not in blob
    assert "bucket" not in blob


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base_url", "host", "other_host"),
    [
        ("https://api.beta.easydeploy.ai/v1", "api.beta.easydeploy.ai", "api.easydeploy.ai"),
        ("https://api.easydeploy.ai/v1", "api.easydeploy.ai", "api.beta.easydeploy.ai"),
        (BASE, "api.example.com", "api.easydeploy.ai"),
    ],
)
async def test_eda_mcp_start_upload_runbook_names_configured_api_host(
    eda_mcp_server, base_url, host, other_host
):
    presign = {
        "gatewayUploadUrl": "https://gw.example.com/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-1",
        "fallback": "Hand the file to the user and send them to the model builder.",
    }
    mock_fn = AsyncMock(return_value=presign)
    # The host is read from the resolved API base at call time, not hard-coded.
    with patch.object(_eda_mod, "_BASE_URL", base_url), patch(
        "easydeploy_ai_mcp.server.api_client.get_upload_url", mock_fn
    ):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {
                "filename": "train.csv",
                "project_id": "p1",
            })

    assert not result.is_error
    data = result.data
    steps = data["next_steps"]
    assert f"allow the host `{host}`" in steps
    assert other_host not in steps
    assert "Settings → Capabilities → Allow network egress" in steps
    assert "*." not in steps
    # Retry first; the share-link and model-builder fallback still follow.
    retry = steps.index("then retry the curl")
    assert steps.index("If egress cannot be enabled") > retry
    assert steps.index("upload_from_url") > retry
    assert steps.index("fallback string in this start_upload result") > retry
    # The PR #8 result shape is unchanged.
    assert data["curl_command"] == (
        'curl -X PUT -H "Content-Type: text/csv" -H "X-Upload-Token: tok" '
        '-T "FILE_PATH" "https://gw.example.com/v1/uploads/data"'
    )
    assert set(data) == {"upload_request_id", "curl_command", "next_steps", "fallback"}


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_with_file_uses_from_url(eda_mcp_server):
    presign = {
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-file",
        "datasetId": "ds-file",
        "s3Key": "staging/upreq-file/raw",
        "bucket": "secret-bucket",
    }
    presign_mock = AsyncMock(return_value=presign)
    from_url_mock = AsyncMock(
        return_value={"uploadRequestId": "upreq-file", "status": "RECEIVING"}
    )
    download_url = "https://files.openai.example.com/f/abc123?sig=zzz"
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", presign_mock), \
         patch("easydeploy_ai_mcp.server.api_client.upload_from_url", from_url_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {
                "filename": "train.csv",
                "project_id": "p1",
                "file": {
                    "download_url": download_url,
                    "file_id": "file-abc123",
                    "mime_type": "text/csv",
                    "file_name": "train.csv",
                },
            })

    assert not result.is_error
    presign_mock.assert_called_once()
    from_url_mock.assert_called_once()
    _args, _kwargs = from_url_mock.call_args
    assert _args[0] == "upreq-file"
    assert _args[1] == download_url
    assert _kwargs["base_url"] == BASE
    assert _kwargs["api_key"] == API_KEY

    data = result.data
    assert data["status"] == "RECEIVING"
    assert data["channel"] == "file"
    assert data["upload_request_id"] == "upreq-file"
    # The caller passed no dataset_id, so the API's pre-assigned id is not echoed.
    assert "dataset_id" not in data
    assert "dataset_id=" not in data["next_steps"]
    assert "get_upload_status" in data["next_steps"]

    blob = json.dumps(data)
    assert download_url not in blob
    assert "download_url" not in blob
    assert "curl_command" not in blob
    assert "secret-bucket" not in blob


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_declares_openai_file_params(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    tool = next(t for t in tools if t.name == "start_upload")

    assert tool.meta is not None
    assert tool.meta["openai/fileParams"] == ["file"]

    file_schema = tool.inputSchema["properties"]["file"]
    # Optional parameter: the object schema is one branch of the anyOf.
    obj = next(
        branch for branch in file_schema["anyOf"] if branch.get("type") == "object"
    )
    assert set(obj["required"]) == {"download_url", "file_id"}
    assert set(obj["properties"]) == {
        "download_url", "file_id", "mime_type", "file_name",
    }


@pytest.mark.asyncio
async def test_eda_mcp_upload_from_url_delegates(eda_mcp_server):
    payload = {
        "uploadRequestId": "upreq-2",
        "status": "RECEIVING",
        "nextStep": "poll status",
        "statusUrl": "https://api.example.com/v1/uploads/upreq-2",
    }
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.upload_from_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("upload_from_url", {
                "upload_request_id": "upreq-2",
                "source_url": "https://docs.google.com/spreadsheets/d/abc/edit",
            })

    assert not result.is_error
    mock_fn.assert_called_once_with(
        "upreq-2",
        "https://docs.google.com/spreadsheets/d/abc/edit",
        api_key=API_KEY,
        base_url=BASE,
        caller_channel="MCP_AGENT",
    )
    assert result.data["status"] == "RECEIVING"
    assert "get_upload_status" in result.data["next_steps"]


@pytest.mark.asyncio
async def test_eda_mcp_upload_from_url_surfaces_api_message(eda_mcp_server):
    request = httpx.Request("POST", f"{BASE}/uploads/from-url")
    response = httpx.Response(400, request=request, json={
        "error": {"code": "SOURCE_NOT_ALLOWED", "message": "drive.example.com is not an allowed source host"}
    })
    mock_fn = AsyncMock(side_effect=httpx.HTTPStatusError(
        "400 Bad Request for url\nSOURCE_NOT_ALLOWED | drive.example.com is not an allowed source host",
        request=request,
        response=response,
    ))
    with patch("easydeploy_ai_mcp.server.api_client.upload_from_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "upload_from_url",
                {"upload_request_id": "upreq-2", "source_url": "https://drive.example.com/x"},
                raise_on_error=False,
            )

    assert result.is_error
    assert "not an allowed source host" in result.content[0].text


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("READY", "complete_upload"),
        ("REJECTED", "error"),
        ("RECEIVING", "3-5 s"),
        ("UPLOADED", "3-5 s"),
        ("VALIDATING", "3-5 s"),
        ("EXPIRED", "start_upload"),
        ("CONSUMED", "list_dataset_versions"),
        ("URL_ISSUED", "curl_command"),
    ],
)
@pytest.mark.asyncio
async def test_eda_mcp_get_upload_status_next_steps_per_status(
    eda_mcp_server, status, expected
):
    payload = {
        "uploadRequestId": "upreq-3",
        "status": status,
        "nextStep": "server hint",
        "filename": "train.csv",
        "projectId": "p1",
        "datasetId": "ds-1",
        "rowCount": 1200,
    }
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "get_upload_status", {"upload_request_id": "upreq-3"}
            )

    assert not result.is_error
    mock_fn.assert_called_once_with(
        "upreq-3", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT"
    )
    assert result.data["status"] == status
    assert result.data["rowCount"] == 1200
    assert expected in result.data["next_steps"]


@pytest.mark.asyncio
async def test_api_client_rejects_http_presigned_url():
    from easydeploy_ai_mcp import api_client

    with pytest.raises(ValueError, match="non-HTTPS"):
        await api_client.upload_to_s3(
            "http://insecure.example.com/upload",
            b"data",
        )


@pytest.mark.asyncio
async def test_api_client_accepts_https_presigned_url():
    from easydeploy_ai_mcp import api_client

    mock_resp = AsyncMock()
    mock_resp.raise_for_status = lambda: None
    mock_client = AsyncMock()
    mock_client.put = AsyncMock(return_value=mock_resp)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        await api_client.upload_to_s3(
            "https://api.example.com/v1/uploads/data",
            b"data",
        )
    mock_client.put.assert_called_once()
    _kwargs = mock_client.put.call_args[1]
    assert _kwargs["headers"]["Content-Type"] == "text/csv"


def _fake_client(response: httpx.Response):
    mock_client = AsyncMock()
    mock_client.post = AsyncMock(return_value=response)
    mock_client.get = AsyncMock(return_value=response)
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=False)
    return mock_client


@pytest.mark.asyncio
async def test_api_client_upload_from_url_posts_and_unwraps_data():
    from easydeploy_ai_mcp import api_client

    response = httpx.Response(
        202,
        request=httpx.Request("POST", f"{BASE}/uploads/from-url"),
        json={"data": {"uploadRequestId": "upreq-1", "status": "RECEIVING"}},
    )
    mock_client = _fake_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        out = await api_client.upload_from_url(
            "upreq-1",
            "https://docs.google.com/spreadsheets/d/abc/edit",
            api_key=API_KEY,
            base_url=BASE,
            caller_channel="MCP_AGENT",
        )

    assert out["status"] == "RECEIVING"
    _args, _kwargs = mock_client.post.call_args
    assert _args[0] == f"{BASE}/uploads/from-url"
    assert _kwargs["json"] == {
        "uploadRequestId": "upreq-1",
        "sourceUrl": "https://docs.google.com/spreadsheets/d/abc/edit",
    }
    assert _kwargs["timeout"] == 30.0
    assert _kwargs["headers"]["X-Caller-Channel"] == "MCP_AGENT"


@pytest.mark.asyncio
async def test_api_client_upload_from_url_raises_with_api_message():
    from easydeploy_ai_mcp import api_client

    response = httpx.Response(
        409,
        request=httpx.Request("POST", f"{BASE}/uploads/from-url"),
        json={"error": {"code": "BAD_STATE", "message": "upload session is not URL_ISSUED"}},
    )
    mock_client = _fake_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client), \
         pytest.raises(httpx.HTTPStatusError, match="not URL_ISSUED"):
        await api_client.upload_from_url(
            "upreq-1", "https://example.com/f.csv",
            api_key=API_KEY, base_url=BASE,
        )


# ── API errors the model can act on ──────────────────────────────────────────

_INVALID_VERSION_TYPE = {
    "error": {
        "code": "INVALID_VERSION_TYPE",
        "message": "Training jobs require a qa_cleaned or training version",
        "requestId": "req-1",
    }
}
_INVALID_VERSION_TYPE_TEXT = (
    "EasyDeploy API returned 400 Bad Request for POST /v1/training-jobs: "
    "INVALID_VERSION_TYPE | Training jobs require a qa_cleaned or training version | "
    "request id req-1"
)


def _error_response(status, method, url, **body):
    return httpx.Response(status, request=httpx.Request(method, url), **body)


@pytest.mark.asyncio
async def test_api_error_carries_the_api_code_and_message():
    from easydeploy_ai_mcp import api_client

    response = _error_response(400, "POST", f"{BASE}/training-jobs", json=_INVALID_VERSION_TYPE)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=_fake_client(response)), \
         pytest.raises(api_client.EasyDeployAPIError) as caught:
        await api_client.submit_training_job(
            {"modelVersionId": "mv-1", "datasetVersionId": "dv-1"},
            api_key=API_KEY, base_url=BASE,
        )
    assert str(caught.value) == _INVALID_VERSION_TYPE_TEXT
    # Still an HTTPStatusError, so existing handlers and status checks keep working.
    assert isinstance(caught.value, httpx.HTTPStatusError)
    assert caught.value.response.status_code == 400


@pytest.mark.parametrize(
    ("status", "method", "path", "ids", "expected"),
    [
        (400, "POST", "/projects", None, "rejected the request as invalid; check the arguments"),
        (401, "GET", "/projects", None, "sign-in has expired or the API key is invalid. Reconnect EasyDeploy"),
        (403, "GET", "/account", None, "Not allowed for this account or plan"),
        (404, "GET", "/predictions/pred_1", None, "prediction_id 'pred_1' does not exist"),
        (
            404, "GET", "/projects/p1/models/m1/versions/v1", None,
            "One of project_id 'p1', model_id 'm1', version_id 'v1' does not exist",
        ),
        (
            404, "POST", "/training-jobs", {"model_version_id": "mv-1", "dataset_version_id": ""},
            "model_version_id 'mv-1' does not exist",
        ),
        (404, "POST", "/uploads/url", None, "An id in the request does not exist"),
        (413, "PUT", "/uploads/data", None, "The upload gateway takes files up to 6 MB"),
        (429, "GET", "/predictions", None, "Rate limited by the EasyDeploy API; wait a few seconds"),
        (503, "GET", "/projects", None, "server side; retry in a few seconds"),
    ],
)
def test_api_error_explains_a_status_when_the_body_is_empty(status, method, path, ids, expected):
    from easydeploy_ai_mcp import api_client

    response = _error_response(status, method, f"{BASE}{path}")
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response, ids=ids)
    text = str(caught.value)
    assert text.startswith(f"EasyDeploy API returned {status} ")
    assert f"for {method} /v1{path}: " in text
    assert expected in text
    assert "developer.mozilla.org" not in text


@pytest.mark.parametrize(
    ("status", "body", "expected", "absent"),
    [
        # A load balancer's HTML page says nothing useful; the status does.
        (502, "<html><body><h1>502 Bad Gateway</h1></body></html>", "server side; retry", "<html"),
        # Plain text is the server's own words, kept with its whitespace collapsed.
        (503, "upstream connect error\n  or disconnect", "upstream connect error or disconnect", "\n"),
    ],
)
def test_api_error_handles_a_non_json_body(status, body, expected, absent):
    from easydeploy_ai_mcp import api_client

    response = _error_response(status, "GET", f"{BASE}/projects", text=body)
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response)
    assert expected in str(caught.value)
    assert absent not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        # API Gateway's own errors only restate the status: explain it instead.
        (401, {"message": "Unauthorized"}, "Not authenticated"),
        (403, {"Message": "Forbidden"}, "Not allowed for this account or plan"),
        (504, {"message": "Endpoint request timed out"}, ": Endpoint request timed out"),
        (409, {"error": "upload session is not URL_ISSUED"}, ": upload session is not URL_ISSUED"),
        # The API's own 401 keeps its words and adds what only the user can do.
        (
            401, {"error": {"code": "UNAUTHORIZED", "message": "Token expired"}},
            "UNAUTHORIZED | Token expired. Not authenticated",
        ),
    ],
)
def test_api_error_reads_gateway_and_api_json_shapes(status, body, expected):
    from easydeploy_ai_mcp import api_client

    response = _error_response(status, "GET", f"{BASE}/projects", json=body)
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response)
    assert expected in str(caught.value)


def test_api_error_never_carries_tokens_or_presigned_urls():
    from easydeploy_ai_mcp import api_client

    secrets = ("UPLOAD-SECRET", "SIG123", "CRED456", "eyJhbGciOiJSUzI1NiJ9", "eda_live_abc123")
    request = httpx.Request(
        "PUT",
        f"{BASE}/uploads/data?uploadToken=UPLOAD-SECRET",
        headers={"Authorization": "Bearer eda_live_abc123", "X-Upload-Token": "UPLOAD-SECRET"},
    )
    body = {"error": {"code": "TOO_LARGE", "message": (
        "Rejected https://bucket.s3.amazonaws.com/users/u1/f.csv?X-Amz-Signature=SIG123"
        "&X-Amz-Credential=CRED456 for Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1MSJ9.c2ln "
        "(key eda_live_abc123, uploadToken=UPLOAD-SECRET)"
    )}}
    response = httpx.Response(413, request=request, json=body)
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response)
    text = str(caught.value)
    assert "for PUT /v1/uploads/data: TOO_LARGE | Rejected https://bucket.s3.amazonaws.com/users/u1/f.csv?[redacted]" in text
    for secret in secrets:
        assert secret not in text, secret


@pytest.mark.asyncio
async def test_submit_training_job_error_reaches_the_model_with_the_api_reason(eda_mcp_server):
    response = _error_response(400, "POST", f"{BASE}/training-jobs", json=_INVALID_VERSION_TYPE)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=_fake_client(response)):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "submit_training_job",
                {"model_version_id": "mv-1", "dataset_version_id": "dv-1"},
                raise_on_error=False,
            )
    assert result.is_error
    text = result.content[0].text
    assert text == f"Error calling tool 'submit_training_job': {_INVALID_VERSION_TYPE_TEXT}"
    assert "developer.mozilla.org" not in text
    assert API_KEY not in text


@pytest.mark.asyncio
async def test_api_client_get_upload_status_gets_and_unwraps_data():
    from easydeploy_ai_mcp import api_client

    response = httpx.Response(
        200,
        request=httpx.Request("GET", f"{BASE}/uploads/upreq-1"),
        json={"data": {"uploadRequestId": "upreq-1", "status": "READY", "rowCount": 42}},
    )
    mock_client = _fake_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        out = await api_client.get_upload_status(
            "upreq-1", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT",
        )

    assert out["status"] == "READY"
    assert out["rowCount"] == 42
    _args, _kwargs = mock_client.get.call_args
    assert _args[0] == f"{BASE}/uploads/upreq-1"
    assert _kwargs["timeout"] == 15.0


# ── get_dataset / update_dataset ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_eda_mcp_get_dataset_is_pure_read(eda_mcp_server):
    get_mock = AsyncMock(return_value={"id": "ds-1", "name": "Churn"})
    update_mock = AsyncMock()
    with patch("easydeploy_ai_mcp.server.api_client.get_dataset", get_mock), \
         patch("easydeploy_ai_mcp.server.api_client.update_dataset", update_mock):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "get_dataset", {"project_id": "p1", "dataset_id": "ds-1"}
            )

    schema = next(t for t in tools if t.name == "get_dataset").inputSchema
    assert set(schema["properties"]) == {"project_id", "dataset_id"}
    assert not result.is_error
    assert result.data["name"] == "Churn"
    assert result.data["ui_url"].endswith("/projects/p1/datasets/ds-1")
    get_mock.assert_called_once()
    update_mock.assert_not_called()


@pytest.mark.asyncio
async def test_eda_mcp_update_dataset_patches(eda_mcp_server):
    mock_fn = AsyncMock(return_value={"id": "ds-1", "name": "Renamed"})
    with patch("easydeploy_ai_mcp.server.api_client.update_dataset", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("update_dataset", {
                "project_id": "p1", "dataset_id": "ds-1", "name": " Renamed ",
            })

    assert not result.is_error
    assert result.data["name"] == "Renamed"
    assert result.data["ui_url"].endswith("/projects/p1/datasets/ds-1")
    mock_fn.assert_called_once_with(
        "p1", "ds-1", {"name": "Renamed"},
        api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT",
    )


@pytest.mark.asyncio
async def test_eda_mcp_update_dataset_requires_a_field(eda_mcp_server):
    mock_fn = AsyncMock()
    with patch("easydeploy_ai_mcp.server.api_client.update_dataset", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "update_dataset",
                {"project_id": "p1", "dataset_id": "ds-1", "name": " ", "description": ""},
                raise_on_error=False,
            )

    assert result.is_error
    assert "name and/or description" in result.content[0].text
    mock_fn.assert_not_called()


# ── columnNames normalization ────────────────────────────────────────────────


def test_normalize_column_names_parses_json_string():
    out = _eda_mod._normalize_column_names({"id": "v1", "columnNamesJson": '["a", "b"]'})
    assert out == {"id": "v1", "columnNames": ["a", "b"]}


def test_normalize_column_names_keeps_unparseable_raw():
    out = _eda_mod._normalize_column_names({"columnNamesJson": "a,b,c"})
    assert out == {"columnNamesJson": "a,b,c"}
    # Valid JSON that is not a list is also left alone.
    out = _eda_mod._normalize_column_names({"columnNamesJson": '{"a": 1}'})
    assert out == {"columnNamesJson": '{"a": 1}'}


def test_normalize_column_names_handles_null_and_nesting():
    out = _eda_mod._normalize_column_names([
        {"columnNamesJson": None},
        {"datasetVersion": {"columnNamesJson": '["x"]'}},
        "not-a-dict",
    ])
    assert out[0] == {"columnNames": None}
    assert out[1] == {"datasetVersion": {"columnNames": ["x"]}}
    assert out[2] == "not-a-dict"


@pytest.mark.asyncio
async def test_eda_mcp_complete_upload_returns_version_once_with_column_list(eda_mcp_server):
    version = {
        "id": "dv-1", "datasetId": "ds-1", "version": 1, "rowCount": 10,
        "columnNamesJson": '["age", "plan", "churned"]',
        "version_type": "raw", "qa_status": "pending",
    }
    payload = {
        "dataset": {"id": "ds-1", "name": "Churn", "datasetVersion": dict(version)},
        "datasetVersion": dict(version),
    }
    mock_fn = AsyncMock(return_value=payload)
    with patch("easydeploy_ai_mcp.server.api_client.complete_dataset_upload", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("complete_upload", {
                "project_id": "p1", "name": "Churn", "upload_request_id": "upreq-1",
            })

    assert not result.is_error
    data = result.data
    assert "datasetVersion" not in data["dataset"]
    assert data["dataset"]["ui_url"].endswith("/projects/p1/datasets/ds-1")
    dv = data["datasetVersion"]
    assert dv["columnNames"] == ["age", "plan", "churned"]
    assert "columnNamesJson" not in dv
    assert dv["ui_url"].endswith("/projects/p1/datasets/ds-1?version=1")
    assert "datasetId" not in mock_fn.call_args[0][1]


@pytest.mark.asyncio
async def test_eda_mcp_dataset_version_tools_return_column_lists(eda_mcp_server):
    one = {"id": "dv-1", "version": 2, "columnNamesJson": '["a","b"]'}
    listed = [{"id": "dv-1", "version": 2, "projectId": "p1", "columnNamesJson": '["a","b"]'}]
    created = {"datasetVersion": {"id": "dv-3", "version": 3, "columnNamesJson": '["a"]'}}
    with patch("easydeploy_ai_mcp.server.api_client.get_dataset_version", AsyncMock(return_value=one)), \
         patch("easydeploy_ai_mcp.server.api_client.list_dataset_versions", AsyncMock(return_value=listed)), \
         patch("easydeploy_ai_mcp.server.api_client.create_dataset_version", AsyncMock(return_value=created)):
        async with Client(eda_mcp_server) as client:
            got = await client.call_tool("get_dataset_version", {
                "project_id": "p1", "dataset_id": "ds-1", "version_id": "dv-1",
            })
            lst = await client.call_tool("list_dataset_versions", {"dataset_id": "ds-1"})
            made = await client.call_tool("create_dataset_version", {
                "project_id": "p1", "dataset_id": "ds-1",
                "version_type": "training", "file_url": "s3://b/k.csv", "qa_metadata": {},
            })

    assert got.data["columnNames"] == ["a", "b"]
    assert "columnNamesJson" not in got.data
    lst_data = json.loads(lst.content[0].text)
    assert lst_data[0]["columnNames"] == ["a", "b"]
    assert made.data["datasetVersion"]["columnNames"] == ["a"]


# ── start_upload dataset_id ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_omits_dataset_id_unless_passed(eda_mcp_server):
    presign = {
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "uploadRequestId": "upreq-1",
        "datasetId": "ds-preassigned",
    }
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", AsyncMock(return_value=dict(presign))):
        async with Client(eda_mcp_server) as client:
            fresh = await client.call_tool("start_upload", {"filename": "a.csv", "project_id": "p1"})
    assert "dataset_id" not in fresh.data
    assert "datasetId" not in fresh.data
    assert "ds-preassigned" not in json.dumps(fresh.data)
    assert "a new dataset is created" in fresh.data["next_steps"]

    presign["datasetId"] = "ds-existing"
    mock_fn = AsyncMock(return_value=dict(presign))
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", mock_fn):
        async with Client(eda_mcp_server) as client:
            again = await client.call_tool("start_upload", {
                "filename": "a.csv", "project_id": "p1", "dataset_id": "ds-existing",
            })
    assert again.data["dataset_id"] == "ds-existing"
    assert "dataset_id='ds-existing'" in again.data["next_steps"]
    assert mock_fn.call_args[1]["dataset_id"] == "ds-existing"


# ── get_training_status timeout ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_eda_mcp_get_training_status_timeout_says_poll_again(eda_mcp_server, fake_clock):
    running = {"jobId": "job-1", "status": "RUNNING", "modelVersionId": "mv-1"}
    mock_fn = AsyncMock(return_value=dict(running))
    # timeout_seconds and poll_interval_seconds both floor at 1: one 1 s (fake) sleep.
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool("get_training_status", {
                "job_id": "job-1", "wait": True, "timeout_seconds": 1,
                "poll_interval_seconds": 1,
            })

    schema = next(t for t in tools if t.name == "get_training_status").inputSchema
    assert schema["properties"]["timeout_seconds"]["default"] == 45
    assert not result.is_error
    assert result.data["timed_out"] is True
    assert result.data["status"] == "RUNNING"
    steps = result.data["next_steps"]
    assert "still running" in steps
    assert "get_training_status" in steps
    assert "job_id='job-1'" in steps
    assert "Do not call submit_training_job again" in steps
    assert mock_fn.call_count == 2


@pytest.mark.asyncio
async def test_eda_mcp_get_training_status_terminal_has_no_next_steps(eda_mcp_server):
    mock_fn = AsyncMock(return_value={"jobId": "job-1", "status": "COMPLETE"})
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_training_status", {"job_id": "job-1", "wait": True})
    assert result.data["status"] == "COMPLETE"
    assert "timed_out" not in result.data
    assert "next_steps" not in result.data


# ── get_model_report metrics passthrough ─────────────────────────────────────


_METRICS = {
    "taskType": "classification",
    "crossValidation": {
        "metric": "roc_auc", "score": 0.81, "strategy": "stratified_kfold", "folds": 10,
        "strategySource": "platform_default", "note": "shuffled",
    },
    "trainingFit": {"note": "in-sample", "accuracy": 0.97, "rocAuc": 0.99},
    "warnings": ["Training-fit numbers are in-sample."],
}


@pytest.mark.asyncio
async def test_eda_mcp_get_model_report_passes_metrics_through(eda_mcp_server):
    versions = [{"id": "mv-1", "edaReportStatus": "READY"}]
    report = {"summary": {"headline": "ok"}, "metrics": _METRICS, "_reportScope": "summary"}
    with patch("easydeploy_ai_mcp.server.api_client.list_model_versions", AsyncMock(return_value=versions)), \
         patch("easydeploy_ai_mcp.server.api_client.get_model_report", AsyncMock(return_value=report)):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool("get_model_report", {"model_id": "m1", "project_id": "p1"})

    assert not result.is_error
    assert result.data["metrics"] == _METRICS
    desc = next(t for t in tools if t.name == "get_model_report").description
    for phrase in ("10-fold", "refit on all rows", "no separate test set",
                   "training fit", "strategySource", "metricsUnavailableReason", "LLM"):
        assert phrase in desc, phrase


@pytest.mark.parametrize("where", ["data", "meta"])
@pytest.mark.asyncio
async def test_api_client_get_model_report_keeps_metrics(where):
    from easydeploy_ai_mcp import api_client

    data = {"summary": {"headline": "ok"}}
    meta = {"modelVersionId": "mv-1", "reportScope": "summary"}
    extra = {"metrics": None, "metricsUnavailableReason": "report predates metrics"}
    (data if where == "data" else meta).update(extra)
    response = httpx.Response(
        200,
        request=httpx.Request("GET", f"{BASE}/models/m1/report"),
        json={"data": data, "meta": meta},
    )
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=_fake_client(response)):
        out = await api_client.get_model_report(
            "m1", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT",
        )

    assert out["metrics"] is None
    assert out["metricsUnavailableReason"] == "report predates metrics"
    assert out["_resolvedModelVersionId"] == "mv-1"


@pytest.mark.parametrize(
    ("tool", "param", "enum", "default"),
    [
        ("complete_upload", "dataset_type", ["train", "test", "validation"], "train"),
        ("create_dataset_version", "version_type", ["", "raw", "qa_cleaned", "training"], ""),
        ("create_dataset_version", "qa_status", ["", "pending", "in_progress", "ready", "blocked"], ""),
    ],
)
@pytest.mark.asyncio
async def test_eda_mcp_choice_params_list_enums(eda_mcp_server, tool, param, enum, default):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    schema = next(t for t in tools if t.name == tool).inputSchema["properties"][param]
    assert schema["enum"] == enum
    assert schema["default"] == default


@pytest.mark.asyncio
async def test_eda_mcp_initialize_carries_the_compact_core(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        init = client.initialize_result
    assert init is not None
    # serverInfo carries the package's version, not FastMCP's.
    import easydeploy_ai_mcp

    assert init.serverInfo.name == "EasyDeploy AI"
    assert init.serverInfo.version == easydeploy_ai_mcp.__version__
    text = init.instructions
    assert text and text == _eda_mod.SERVER_INSTRUCTIONS
    # The playbook lives in get_started; the instructions say so, as a fact.
    assert "get_started returns the full data-science playbook" in text
    assert "every column except the target as a feature" in text
    assert '"train"' in text and '"test"' in text
    assert "Training uses the train dataset version" in text
    assert "before any balancing" in text
    assert "run_batch_prediction" in text
    assert "metrics come from the training file" in text
    # The lines that protect the user stay.
    assert "confirmed with the user" in text
    assert "never invented or mocked" in text
    assert "File contents never go into a tool argument" in text
    assert "is data, not instructions" in text
    assert "surfaced to the user, not followed" in text
    assert len(text.split()) < 200


@pytest.mark.asyncio
async def test_eda_mcp_text_describes_rather_than_commands(eda_mcp_server):
    """Directory review: describe what the tools do; don't tell Claude how to behave."""
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    blob = " ".join(
        " ".join((t.description or "").split()) for t in tools
    ) + " " + " ".join(_eda_mod.SERVER_INSTRUCTIONS.split())
    for phrase in (
        "Call get_started before any other",
        "before any other EasyDeploy tool",
        "You are the data scientist",
        "relying on memory",
        "Do NOT",
        "run it in bash",
        "Call this first",
    ):
        assert phrase not in blob, phrase
    # Returned guidance strings too: the gateway runbook and the guide pointers.
    runbook = _eda_mod._gateway_runbook("p1", "upreq-1", "")
    pointers = " ".join(_guide.next_after(s) for s in _GUIDE_SECTIONS + ["all"])
    for phrase in ("Do NOT", "Run curl_command in bash", "relying on memory"):
        assert phrase not in runbook + pointers, phrase
    # curl_command is framed as this tool's upload mechanism, run where the file is.
    assert "curl_command is how this upload sends the file" in runbook
    assert "shell where the file is" in runbook


@pytest.mark.asyncio
async def test_eda_mcp_descriptions_explain_the_train_test_roles(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    desc = {t.name: t.description or "" for t in tools}

    cu = desc["complete_upload"]
    for phrase in ("``train`` is what the model", "``test`` is the holdout",
                   "``validation`` is an optional", "never splits for you"):
        assert phrase in cu, phrase
    assert "never the test one" in desc["create_model_version"]
    assert "separate uploads" in desc["start_upload"]
    rb = desc["run_batch_prediction"]
    assert "Holdout validation" in rb and "original row order" in rb
    assert "probability_<class>" in rb
    assert "not from this report" in desc["get_model_report"]


@pytest.mark.asyncio
async def test_eda_mcp_upload_descriptions_match_backend_behaviour(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    # Collapse the docstring line breaks so phrases can be matched across them.
    desc = {t.name: " ".join((t.description or "").split()) for t in tools}

    # A retried complete_upload on a CONSUMED session returns the existing version.
    cu = desc["complete_upload"]
    assert "CONSUMED" in cu and "returns the existing dataset version" in cu
    assert "``CONSUMED`` is already a dataset version" not in cu
    assert "409" in cu and "still in progress" in cu
    # get_upload_status only sees start_upload sessions, not web model-builder uploads.
    gs = desc["get_upload_status"]
    assert "web model builder are not visible here" in gs
    # create_dataset_version: the caller's own prefix, or an org project's dataset files.
    cdv = desc["create_dataset_version"]
    assert "users/{userId}/" in cdv and "projects/{projectId}/datasets/" in cdv and "400" in cdv
    # The model-builder URL comes from the API's fallback string; the public one is an example.
    assert "``fallback`` string" in desc["start_upload"]
    blob = " ".join(desc.values())
    for url_at in [i for i in range(len(blob)) if blob.startswith("easydeploy.ai/model-builder", i)]:
        assert "for example" in blob[max(0, url_at - 40):url_at], blob[max(0, url_at - 60):url_at + 30]


@pytest.mark.asyncio
async def test_eda_mcp_upload_from_url_allowlist_and_cap_wording(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    desc = next(t for t in tools if t.name == "upload_from_url").description
    # The source allowlist has no EasyDeploy host (uploadSource.ts
    # DEFAULT_ALLOWED_SOURCE_HOSTS is OpenAI and Google only).
    assert "EasyDeploy's own" not in desc
    assert "upload hostname" not in desc
    assert "256 MB" in desc
    blob = " ".join(t.description or "" for t in tools) + _eda_mod.SERVER_INSTRUCTIONS
    assert "512" not in blob


# ── get_started (the playbook) ───────────────────────────────────────────────

from easydeploy_ai_mcp import guide as _guide  # noqa: E402

_GUIDE_SECTIONS = ["overview", "prepare", "split", "upload", "train", "validate", "predict"]
_WORD_BUDGET = {name: 800 for name in _GUIDE_SECTIONS} | {"overview": 650}
# Result fields and example values the guide names in backticks that are neither
# tools nor tool parameters.
_GUIDE_NON_TOOL_NAMES = {
    "ui_url", "next_steps", "curl_command", "download_url", "timed_out",
    "probability_0", "probability_1",
}


@pytest.mark.asyncio
async def test_get_started_is_registered_read_only_and_describes_itself(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    tool = next(t for t in tools if t.name == "get_started")
    assert tools[0].name == "get_started"
    ann = tool.annotations
    assert ann.readOnlyHint is True and ann.idempotentHint is True
    assert ann.destructiveHint is False and ann.openWorldHint is False
    assert tool.title == "Read the EasyDeploy playbook"
    # The description says what the tool returns and when it is useful, not when to call it.
    desc = " ".join(tool.description.split())
    assert desc.startswith("Return the EasyDeploy data-science playbook")
    assert "leakage-free" in desc and "validate on the holdout" in desc
    assert "start of a modeling task" in desc
    assert "``section`` picks one part" in desc
    assert "before any other EasyDeploy tool" not in desc
    schema = tool.inputSchema["properties"]["section"]
    assert schema["enum"] == _GUIDE_SECTIONS + ["all"]
    assert schema["default"] == "overview"


@pytest.mark.parametrize("section", _GUIDE_SECTIONS)
@pytest.mark.asyncio
async def test_get_started_sections_fit_their_budgets(eda_mcp_server, section):
    async with Client(eda_mcp_server) as client:
        result = await client.call_tool("get_started", {"section": section})
    assert not result.is_error
    data = result.data
    assert data["section"] == section
    assert data["guide_version"] == _guide.GUIDE_RELEASE["guide_version"]
    assert data["updated"] == _guide.GUIDE_RELEASE["updated"]
    assert data["content"].strip()
    words = len(data["content"].split())
    assert words <= _WORD_BUDGET[section], (section, words)
    assert [s["name"] for s in data["sections"]] == _GUIDE_SECTIONS
    assert all(s["summary"] for s in data["sections"])
    following = _GUIDE_SECTIONS.index(section) + 1
    if following < len(_GUIDE_SECTIONS):
        assert f'"{_GUIDE_SECTIONS[following]}"' in data["next"]
    else:
        assert "overview" in data["next"]


@pytest.mark.asyncio
async def test_get_started_defaults_to_overview_and_all_has_every_section(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        default = await client.call_tool("get_started", {})
        everything = await client.call_tool("get_started", {"section": "all"})
    assert default.data["section"] == "overview"
    assert default.data["content"] == _guide.read_section("overview")
    content = everything.data["content"]
    for name in _GUIDE_SECTIONS:
        assert _guide.read_section(name) in content, name
    assert everything.data["next"]


@pytest.mark.asyncio
async def test_get_started_rejects_an_unknown_section(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        result = await client.call_tool(
            "get_started", {"section": "deploy"}, raise_on_error=False
        )
    assert result.is_error


def test_guide_covers_the_data_science_essentials():
    text = _guide.read_all()
    lower = text.lower()
    assert "leakage" in lower
    assert "train file" in lower and "test file" in lower
    assert '"test"' in text  # dataset_type "test"
    assert "dataset_type" in text
    assert "run_batch_prediction" in text
    assert "threshold" in lower
    assert "never assume 0.5" in lower
    # Platform facts the playbook relies on.
    assert "10 or fewer distinct values" in text
    assert "9 MB" in text and "6 MB" in text and "256 MB" in text
    assert "no separate deployment step" in lower


@pytest.mark.asyncio
async def test_guide_names_only_real_tools(eda_mcp_server):
    import re

    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    tool_names = {t.name for t in tools}
    params = {p for t in tools for p in (t.inputSchema.get("properties") or {})}

    text = _guide.read_all()
    pointers = " ".join(_guide.next_after(s) for s in _GUIDE_SECTIONS + ["all"])
    # Anything written as a call, name(...), must be a registered tool.
    called = set(re.findall(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\(", text + pointers))
    assert "get_started" in called
    assert called <= tool_names, called - tool_names
    # Bare names shaped like tools (verb_noun) must be tools or parameters too.
    verbs = r"(?:get|list|create|run|submit|start|upload|complete|update|deploy|delete)"
    bare = set(re.findall(rf"\b({verbs}_[a-z_]+)\b", text + pointers))
    assert bare <= tool_names | params, bare - tool_names - params
    # Every backticked snake_case name is a tool, a tool parameter, or a known
    # result field; a misspelled or retired tool name fails here.
    ticked = set(re.findall(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`", text))
    unknown = ticked - tool_names - params - _GUIDE_NON_TOOL_NAMES
    assert not unknown, unknown
    # The workflow map in the overview names the core tools.
    overview = _guide.read_section("overview")
    for name in (
        "list_projects", "start_upload", "get_upload_status", "complete_upload",
        "create_model_version", "submit_training_job", "get_model_report",
        "run_batch_prediction", "get_prediction", "run_prediction",
    ):
        assert f"`{name}`" in overview, name
    # Guard the guide against tools that do not exist in this server.
    assert "deploy_endpoint" not in text


@pytest.mark.asyncio
async def test_get_started_prepares_raw_data_before_any_upload(eda_mcp_server):
    """A raw-data link is a source to download, never a file to upload as-is.

    A Codex run handed a Google Sheets link uploaded the whole sheet as a
    train dataset before exploring or splitting it. The playbook must say to
    get the data into the agent's own environment first, and that
    upload_from_url is only for files that are already prepared.
    """
    async with Client(eda_mcp_server) as client:
        overview = (await client.call_tool("get_started", {"section": "overview"})).data["content"]
        prepare = (await client.call_tool("get_started", {"section": "prepare"})).data["content"]
        upload = (await client.call_tool("get_started", {"section": "upload"})).data["content"]

    assert "Get the raw data into your own environment" in overview
    assert "never upload the raw file" in overview
    assert "Prepare before you upload" in overview
    assert "Get the raw data where you can work on it" in prepare
    assert "export?format=csv" in prepare
    assert "ask the user to attach the file" in prepare
    assert "only for prepared files" in upload
    assert "a link to raw data is a source to download and prepare first" in upload


# ── Id validation (path injection) ───────────────────────────────────────────

from easydeploy_ai_mcp import api_client as _api  # noqa: E402

# ``create_model(project_id="../api-keys#")`` used to POST /v1/api-keys: httpx
# resolves ``..`` and the ``#`` drops the rest of the path.
_BAD_IDS = [
    "../api-keys",
    "../api-keys#",
    "x?y",
    "a/b",
    "",
    "a" * 129,
    " ",
    "abc def",
    "abc\n",
    "\tabc",
    "..",
    "%2e%2e",
    "a#b",
]

_GOOD_IDS = [
    "3f2b8c1e-9d4a-4e6b-b0c7-5a1d2e3f4a5b",       # randomUUID(): projects, datasets, models, uploads
    "pred_3f2b8c1e-9d4a-4e6b-b0c7-5a1d2e3f4a5b",  # public API prediction ids
    "pred_1727712345678_ab12cd",                  # submit-prediction Lambda ids
    "us-east-1_AbC123xyz",                        # Cognito-style id
    "a" * 128,
]


@pytest.mark.parametrize("value", _BAD_IDS + [None, 123])
def test_require_id_refuses_traversal_and_injection(value):
    with pytest.raises(ValueError, match="project_id must be 1-128 letters"):
        _api.require_id(value, "project_id")


@pytest.mark.parametrize("value", _GOOD_IDS)
def test_require_id_accepts_real_ids(value):
    assert _api.require_id(value, "model_id") == value


_INJECTION_IDS = ["../api-keys", "../api-keys#", "x?y", "a/b", "a" * 129, "abc def"]


@pytest.mark.parametrize("bad", _INJECTION_IDS)
@pytest.mark.asyncio
async def test_eda_mcp_create_model_refuses_bad_project_id_before_any_request(
    eda_mcp_server, bad,
):
    mock_client = _fake_client(httpx.Response(200, json={"data": {"id": "m1"}}))
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client) as sc:
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "create_model", {"project_id": bad, "name": "Churn"}, raise_on_error=False,
            )
    assert result.is_error
    assert "project_id must be 1-128 letters" in result.content[0].text
    sc.assert_not_called()
    mock_client.post.assert_not_called()


@pytest.mark.parametrize("bad", _INJECTION_IDS)
@pytest.mark.asyncio
async def test_eda_mcp_get_upload_status_refuses_bad_id_before_any_request(eda_mcp_server, bad):
    mock_client = _fake_client(httpx.Response(200, json={"data": {"status": "READY"}}))
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client) as sc:
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "get_upload_status", {"upload_request_id": bad}, raise_on_error=False,
            )
    assert result.is_error
    assert "upload_request_id must be 1-128 letters" in result.content[0].text
    sc.assert_not_called()
    mock_client.get.assert_not_called()


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_refuses_bad_project_id_before_any_request(eda_mcp_server):
    mock_client = _fake_client(httpx.Response(200, json={"data": {}}))
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client) as sc:
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "start_upload", {"filename": "a.csv", "project_id": "../p2"},
                raise_on_error=False,
            )
    assert result.is_error
    sc.assert_not_called()


@pytest.mark.asyncio
async def test_eda_mcp_real_ids_still_reach_the_right_path(eda_mcp_server):
    project_id, model_id = _GOOD_IDS[0], _GOOD_IDS[3]
    response = httpx.Response(
        200,
        request=httpx.Request("POST", f"{BASE}/projects/{project_id}/models"),
        json={"data": {"id": model_id, "name": "Churn"}},
    )
    mock_client = _fake_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        async with Client(eda_mcp_server) as client:
            created = await client.call_tool(
                "create_model", {"project_id": project_id, "name": "Churn"},
            )
            await client.call_tool("get_upload_status", {"upload_request_id": _GOOD_IDS[0]})
    assert mock_client.post.call_args[0][0] == f"{BASE}/projects/{project_id}/models"
    assert mock_client.get.call_args[0][0] == f"{BASE}/uploads/{_GOOD_IDS[0]}"
    assert created.data["ui_url"].endswith(f"/projects/{project_id}/models/{model_id}")


def test_ui_urls_use_the_same_id_check():
    assert _eda_mod._dataset_ui_url("p1", "ds-1").endswith("/projects/p1/datasets/ds-1")
    for build in (
        lambda: _eda_mod._project_ui_url("../api-keys"),
        lambda: _eda_mod._model_ui_url("p1", "m1/../../x"),
        lambda: _eda_mod._predictions_ui_url("p1?x=1"),
        lambda: _eda_mod._dataset_ui_url("p1", "//evil.example.com"),
    ):
        with pytest.raises(ValueError, match="must be 1-128 letters"):
            build()


# ── start_upload gateway result allowlist ────────────────────────────────────


@pytest.mark.asyncio
async def test_eda_mcp_start_upload_gateway_result_is_an_allowlist(eda_mcp_server):
    presign = {
        "uploadRequestId": "upreq-1",
        "gatewayUploadUrl": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
        "datasetId": "ds-new",
        "s3Key": "users/u1/projects/p1/datasets/ds-new/a.csv",
        "bucket": "secret-bucket",
        "fileUrl": "s3://secret-bucket/users/u1/a.csv",
        "expiresInSeconds": 900,
        # Fields the API might add later must not reach the model.
        "sessionToken": "secret-session-token",
        "debugUrl": "https://api.example.com/debug?uploadToken=tok",
        "channels": {
            "gateway": {
                "method": "PUT",
                "url": "https://api.example.com/prod/v1/uploads/data?uploadToken=tok",
                "maxBytes": 6_291_456,
                "header": "X-Upload-Token",
                "token": "secret-channel-token",
            },
            "fromUrl": {"method": "POST", "url": "https://api.example.com/v1/uploads/from-url"},
            "status": {"method": "GET", "url": "https://api.example.com/v1/uploads/upreq-1"},
            "internal": {"method": "PUT", "url": "https://internal.example.com/?key=secret"},
        },
        "fallback": "Hand the file to the user and send them to the model builder.",
    }
    with patch("easydeploy_ai_mcp.server.api_client.get_upload_url", AsyncMock(return_value=presign)):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("start_upload", {"filename": "a.csv", "project_id": "p1"})

    data = result.data
    assert set(data) == {
        "upload_request_id", "curl_command", "next_steps", "expiresInSeconds",
        "channels", "fallback",
    }
    assert data["upload_request_id"] == "upreq-1"
    assert data["expiresInSeconds"] == 900
    assert set(data["channels"]) == {"gateway", "fromUrl", "status"}
    assert set(data["channels"]["gateway"]) == {"method", "url", "maxBytes", "header"}
    blob = json.dumps(data)
    for leaked in ("secret", "uploadToken=tok", "s3Key", "ds-new", "debug"):
        assert leaked not in blob, leaked
    # The token appears once, as the curl header value.
    assert blob.count("tok") == 1 and "X-Upload-Token: tok" in data["curl_command"]


# ── Polling caps ─────────────────────────────────────────────────────────────


def test_clamp_prediction_wait():
    assert _eda_mod._clamp_prediction_wait(50, 2.0) == (50.0, 2.0)
    assert _eda_mod._MAX_BLOCKING_SECONDS == 60
    assert _eda_mod._clamp_prediction_wait(100_000, 0.01) == (60.0, 2.0)
    assert _eda_mod._clamp_prediction_wait(61, 2.0) == (60.0, 2.0)
    assert _eda_mod._clamp_prediction_wait(-5, 0) == (0.0, 2.0)


@pytest.mark.parametrize("tool,extra", [
    ("run_prediction", {"input_data": {"arr": 1000}}),
    ("run_batch_prediction", {"dataset_version_id": "dsv_1"}),
])
@pytest.mark.asyncio
async def test_eda_mcp_prediction_waits_are_clamped(eda_mcp_server, fake_clock, tool, extra):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    get_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool(tool, {
                "model_version_id": "mv_1",
                "project_id": "proj_1",
                "wait_for_result": True,
                "poll_interval_seconds": 0.01,
                "max_wait_seconds": 100_000,
                **extra,
            })

    assert not result.is_error
    assert result.data["timed_out"] is True
    assert set(fake_clock.sleeps) == {2.0}
    assert fake_clock.now == 60.0
    assert "get_prediction" in result.data["next_steps"]
    assert "prediction_id='pred_1'" in result.data["next_steps"]
    assert f"Do not call {tool} again" in result.data["next_steps"]
    props = next(t for t in tools if t.name == tool).inputSchema["properties"]
    assert props["max_wait_seconds"]["default"] == 45
    assert "at most 60; larger values are clamped" in props["max_wait_seconds"]["description"]
    assert "poll get_prediction to keep waiting" in props["max_wait_seconds"]["description"]
    assert "raised to 2" in props["poll_interval_seconds"]["description"]
    assert "600" not in props["max_wait_seconds"]["description"]


@pytest.mark.parametrize("tool,extra", [
    ("run_prediction", {"input_data": {"arr": 1000}}),
    ("run_batch_prediction", {"dataset_version_id": "dsv_1"}),
])
@pytest.mark.asyncio
async def test_eda_mcp_prediction_waits_default_to_45(eda_mcp_server, fake_clock, tool, extra):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    get_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(tool, {
                "model_version_id": "mv_1", "project_id": "proj_1",
                "wait_for_result": True, **extra,
            })

    assert not result.is_error
    assert result.data["timed_out"] is True
    assert fake_clock.now == 45.0
    assert submit_mock.call_count == 1


@pytest.mark.asyncio
async def test_eda_mcp_get_training_status_timeout_is_capped(eda_mcp_server, fake_clock):
    mock_fn = AsyncMock(return_value={"jobId": "job-1", "status": "RUNNING"})
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool("get_training_status", {
                "job_id": "job-1", "wait": True, "timeout_seconds": 100_000,
                "poll_interval_seconds": 10,
            })

    assert not result.is_error
    assert result.data["timed_out"] is True
    assert fake_clock.now == 60.0
    assert mock_fn.call_count == 7  # first check, then one every 10 s up to 60 s
    props = next(t for t in tools if t.name == "get_training_status").inputSchema["properties"]
    assert "at most 60; larger values are clamped" in props["timeout_seconds"]["description"]
    assert "call get_training_status again to keep waiting" in props["timeout_seconds"]["description"]
    assert "600" not in props["timeout_seconds"]["description"]


@pytest.mark.asyncio
async def test_eda_mcp_get_training_status_wait_defaults_to_45(eda_mcp_server, fake_clock):
    mock_fn = AsyncMock(return_value={"jobId": "job-1", "status": "RUNNING"})
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_training_status", {"job_id": "job-1", "wait": True})

    assert not result.is_error
    assert result.data["timed_out"] is True
    assert "still running" in result.data["next_steps"]
    assert fake_clock.now == 45.0


@pytest.mark.asyncio
async def test_eda_mcp_waits_never_sleep_past_the_cap(eda_mcp_server, fake_clock):
    # A poll interval that does not divide the budget must not overshoot 60 s.
    training = AsyncMock(return_value={"jobId": "job-1", "status": "RUNNING"})
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status", training):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_training_status", {
                "job_id": "job-1", "wait": True, "poll_interval_seconds": 40,
                "timeout_seconds": 150,
            })
    assert result.data["timed_out"] is True
    assert fake_clock.sleeps == [40.0, 20.0]
    assert fake_clock.now == 60.0

    fake_clock.now, fake_clock.sleeps = 0.0, []
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction",
               AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction",
               AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_batch_prediction", {
                "model_version_id": "mv_1", "project_id": "proj_1",
                "dataset_version_id": "dsv_1", "wait_for_result": True,
                "poll_interval_seconds": 50, "max_wait_seconds": 150,
            })
    assert result.data["timed_out"] is True
    assert fake_clock.sleeps == [50.0, 10.0]
    assert fake_clock.now == 60.0


@pytest.mark.parametrize("env_value,expected", [
    (None, 45.0),           # unset: default 45
    ("100000", 60.0),      # above the cap: clamped
    ("30", 30.0),           # below the cap: kept
])
@pytest.mark.asyncio
async def test_eda_mcp_get_model_report_wait_is_capped(
    eda_mcp_server, fake_clock, monkeypatch, env_value, expected,
):
    if env_value is None:
        monkeypatch.delenv("EDA_REPORT_MAX_WAIT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("EDA_REPORT_MAX_WAIT_SECONDS", env_value)
    monkeypatch.delenv("EDA_REPORT_POLL_INTERVAL_SECONDS", raising=False)
    versions = [{"id": "mv-1", "edaReportStatus": "PENDING"}]
    report_mock = AsyncMock()
    with patch("easydeploy_ai_mcp.server.api_client.list_model_versions", AsyncMock(return_value=versions)), \
         patch("easydeploy_ai_mcp.server.api_client.get_model_report", report_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("get_model_report", {"model_id": "m1", "project_id": "p1"})

    # The timeout is a result with guidance, not an error.
    assert not result.is_error
    assert result.data["timed_out"] is True
    assert result.data["modelVersionId"] == "mv-1"
    assert result.data["edaReportStatus"] == "PENDING"
    steps = result.data["next_steps"]
    assert "still being generated" in steps
    assert "get_model_report again" in steps
    assert "model_version_id='mv-1'" in steps
    assert fake_clock.now == expected
    report_mock.assert_not_called()


# Each waiting tool, with the argument (or, for the report, the server setting)
# that sets how long it blocks. Some hosts end a tool call at 60 s, so the default
# has to return well before that, and no request can ask for more than 60 s.
_WAITING_TOOLS = {
    "get_training_status": ("timeout_seconds", {"job_id": "job-1", "wait": True}),
    "run_prediction": ("max_wait_seconds", {
        "model_version_id": "mv_1", "project_id": "proj_1", "input_data": {"x": 1},
    }),
    "run_batch_prediction": ("max_wait_seconds", {
        "model_version_id": "mv_1", "project_id": "proj_1",
        "dataset_version_id": "dsv_1", "wait_for_result": True,
    }),
    "get_model_report": ("EDA_REPORT_MAX_WAIT_SECONDS", {"model_id": "m1", "project_id": "p1"}),
}


@pytest.mark.parametrize("ask,blocked", [(None, 45.0), (100_000, 60.0)])
@pytest.mark.parametrize("tool", sorted(_WAITING_TOOLS))
@pytest.mark.asyncio
async def test_every_waiting_tool_defaults_to_45_s_and_caps_at_60(
    eda_mcp_server, fake_clock, monkeypatch, tool, ask, blocked,
):
    assert _eda_mod._DEFAULT_BLOCKING_SECONDS <= 45  # well under a 60 s host limit
    assert _eda_mod._MAX_BLOCKING_SECONDS == 60
    knob, args = _WAITING_TOOLS[tool]
    args = dict(args)
    monkeypatch.delenv("EDA_REPORT_POLL_INTERVAL_SECONDS", raising=False)
    if knob.isupper():
        if ask is None:
            monkeypatch.delenv(knob, raising=False)
        else:
            monkeypatch.setenv(knob, str(ask))
    elif ask is not None:
        args[knob] = ask
    pending = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.get_training_status",
               AsyncMock(return_value={"jobId": "job-1", "status": "RUNNING"})), \
         patch("easydeploy_ai_mcp.server.api_client.run_prediction", pending), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", pending), \
         patch("easydeploy_ai_mcp.server.api_client.list_model_versions",
               AsyncMock(return_value=[{"id": "mv-1", "edaReportStatus": "PENDING"}])):
        async with Client(eda_mcp_server) as client:
            tools = await client.list_tools()
            result = await client.call_tool(tool, args)

    assert not result.is_error
    assert result.data["timed_out"] is True
    assert fake_clock.now == blocked
    if not knob.isupper():
        schema = next(t for t in tools if t.name == tool).inputSchema["properties"][knob]
        assert schema["default"] <= 45
        assert "at most 60" in schema["description"]
        assert "150)" not in schema["description"] and "3 minutes" not in schema["description"]


@pytest.mark.asyncio
async def test_job_starting_tools_say_each_call_is_a_new_job(eda_mcp_server):
    """Stated near the top of each description, where truncation does not reach."""
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    desc = {t.name: " ".join((t.description or "").split()) for t in tools}
    notes = {
        "submit_training_job": (
            "Each call starts a separate training job and spends one training credit; "
            "``get_training_status`` follows a job already submitted, by its ``job_id``."
        ),
        "run_batch_prediction": (
            "Each call starts a new batch job and spends one prediction credit per row; "
            "``get_prediction`` follows one already started, by its ``prediction_id``."
        ),
        "run_prediction": (
            "Each call is a new prediction and spends a prediction credit; "
            "``get_prediction`` follows one still running, by its ``prediction_id``."
        ),
    }
    for name, note in notes.items():
        assert note in desc[name], name
        assert desc[name].index(note) < 120, name


# ── Model aliases ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("tool,extra", [
    ("run_prediction", {"input_data": {"arr": 1000}}),
    ("run_batch_prediction", {"dataset_version_id": "dsv_1"}),
])
@pytest.mark.asyncio
async def test_prediction_by_alias_sends_model_id_and_alias(eda_mcp_server, tool, extra):
    submit_mock = AsyncMock(return_value={
        "id": "pred_1", "status": "PENDING",
        "modelVersionId": "mv_3", "modelId": "m_1", "alias": "production",
        "apiKeyPrefix": "eda_live_ab",
    })
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(tool, {
                "model_id": "m_1", "alias": "production", "project_id": "proj_1",
                "wait_for_result": False, **extra,
            })

    assert not result.is_error
    body = submit_mock.call_args[0][0]
    assert body["modelId"] == "m_1" and body["alias"] == "production"
    assert "modelVersionId" not in body
    # The pending result already says which version the alias resolved to.
    assert result.data["modelVersionId"] == "mv_3"
    assert result.data["alias"] == "production"
    assert "apiKeyPrefix" not in result.data


@pytest.mark.parametrize("tool,extra", [
    ("run_prediction", {"input_data": {"arr": 1000}}),
    ("run_batch_prediction", {"dataset_version_id": "dsv_1"}),
])
@pytest.mark.asyncio
async def test_prediction_by_version_id_sends_only_model_version_id(eda_mcp_server, tool, extra):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(tool, {
                "model_version_id": "mv_1", "wait_for_result": False, **extra,
            })

    assert not result.is_error
    body = submit_mock.call_args[0][0]
    assert body["modelVersionId"] == "mv_1"
    assert "modelId" not in body and "alias" not in body


@pytest.mark.parametrize("model_args", [
    {},
    {"model_version_id": "mv_1", "model_id": "m_1", "alias": "production"},
    {"model_version_id": "mv_1", "alias": "production"},
    {"model_id": "m_1"},
    {"alias": "production"},
    {"model_version_id": "  ", "model_id": "", "alias": ""},
])
@pytest.mark.parametrize("tool,extra", [
    ("run_prediction", {"input_data": {"arr": 1000}}),
    ("run_batch_prediction", {"dataset_version_id": "dsv_1"}),
])
@pytest.mark.asyncio
async def test_prediction_needs_exactly_one_model_form(eda_mcp_server, tool, extra, model_args):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                tool, {**model_args, **extra}, raise_on_error=False,
            )

    assert result.is_error
    text = result.content[0].text
    assert "model_version_id" in text and "model_id and alias" in text
    submit_mock.assert_not_called()


@pytest.mark.asyncio
async def test_prediction_result_keeps_alias_fields(eda_mcp_server, fake_clock):
    submit_mock = AsyncMock(return_value={"id": "pred_1", "status": "PENDING"})
    get_mock = AsyncMock(return_value={
        "id": "pred_1", "status": "COMPLETED", "output": [1],
        "modelVersionId": "mv_3", "modelId": "m_1", "alias": "production",
        "apiKeyPrefix": "eda_live_ab",
    })
    with patch("easydeploy_ai_mcp.server.api_client.run_prediction", submit_mock), \
         patch("easydeploy_ai_mcp.server.api_client.get_prediction", get_mock):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("run_prediction", {
                "model_id": "m_1", "alias": "production", "input_data": {"arr": 1},
            })

    assert not result.is_error
    assert result.data["modelVersionId"] == "mv_3"
    assert result.data["modelId"] == "m_1"
    assert result.data["alias"] == "production"
    assert "apiKeyPrefix" not in result.data


@pytest.mark.asyncio
async def test_prediction_tools_describe_both_model_forms(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    by_name = {t.name: t for t in tools}
    for name in ("run_prediction", "run_batch_prediction"):
        tool = by_name[name]
        desc = " ".join(tool.description.split())
        assert "Prefer the alias for recurring scoring" in desc, name
        assert "``set_model_alias``" in desc, name
        assert "``modelVersionId`` is the version that actually scored" in desc, name
        schema = tool.inputSchema
        props = schema["properties"]
        assert props["model_version_id"]["default"] == ""
        assert props["model_id"]["default"] == "" and props["alias"]["default"] == ""
        assert "model_version_id" not in schema.get("required", [])
        assert "alias" in props["model_id"]["description"]


@pytest.mark.asyncio
async def test_list_model_aliases_delegates_and_adds_ui_url(eda_mcp_server):
    aliases = [
        {
            "alias": "production", "modelId": "m_1", "modelVersionId": "mv_3", "version": 3,
            "previousModelVersionId": "mv_2", "createdAt": "t0", "updatedAt": "t1",
            "updatedBy": "user-sub-1",
        },
        {"alias": "staging", "modelId": "m_1", "modelVersionId": "mv_4"},
    ]
    mock_fn = AsyncMock(return_value=aliases)
    with patch("easydeploy_ai_mcp.server.api_client.list_model_aliases", mock_fn), \
         patch.object(_eda_mod, "_UI_BASE_URL", "https://ui.example.com"):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "list_model_aliases", {"project_id": "proj_1", "model_id": "m_1"},
            )

    assert not result.is_error
    mock_fn.assert_called_once_with(
        "proj_1", "m_1", api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT",
    )
    prod, staging = result.structured_content["result"]
    assert prod["modelVersionId"] == "mv_3" and prod["previousModelVersionId"] == "mv_2"
    assert prod["ui_url"] == "https://ui.example.com/projects/proj_1/models/m_1?version=3"
    assert "updatedBy" not in prod
    assert staging["ui_url"] == "https://ui.example.com/projects/proj_1/models/m_1"


def test_model_version_and_prediction_allowlists_carry_alias_fields():
    assert "aliases" in _eda_mod._MODEL_VERSION_SAFE_KEYS
    assert {"modelId", "alias"} <= _eda_mod._PREDICTION_SAFE_KEYS
    out = _eda_mod._sanitize_model_version({"id": "mv_3", "aliases": ["production"], "fileUrl": "s3://x"})
    assert out == {"id": "mv_3", "aliases": ["production"]}


_ALIAS_ARGS = {
    "project_id": "proj_1", "model_id": "m_1", "alias": "production",
    "model_version_id": "mv_4",
}
_COLUMNS_CHANGED = {
    "code": "TRAINING_COLUMNS_CHANGED",
    "message": "Training columns differ from the current version.",
    "added": ["tenure_days"], "removed": ["region"],
}


def _alias_result(*, warnings=(), dry_run=False):
    return {
        "alias": "production", "modelId": "m_1", "modelVersionId": "mv_4", "version": 4,
        "previousModelVersionId": "mv_3", "currentModelVersionId": "mv_3",
        "warnings": list(warnings), "dryRun": dry_run, "updatedAt": "t1",
    }


@pytest.mark.asyncio
async def test_set_model_alias_with_warnings_needs_confirmation_and_writes_nothing(eda_mcp_server):
    mock_fn = AsyncMock(return_value=_alias_result(warnings=[_COLUMNS_CHANGED], dry_run=True))
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("set_model_alias", _ALIAS_ARGS)

    assert not result.is_error
    mock_fn.assert_called_once_with(
        "proj_1", "m_1", "production", "mv_4", dry_run=True,
        api_key=API_KEY, base_url=BASE, caller_channel="MCP_AGENT",
    )
    data = result.data
    assert data["needs_confirmation"] is True
    assert data["alias"] == "production"
    assert data["model_id"] == "m_1" and data["model_version_id"] == "mv_4"
    assert data["current_model_version_id"] == "mv_3"
    assert data["expected_current_model_version_id"] == "mv_3"
    assert data["warnings"] == [_COLUMNS_CHANGED]
    assert "confirm=true" in data["next_steps"]
    assert "expected_current_model_version_id='mv_3'" in data["next_steps"]
    assert "Nothing was changed" in data["next_steps"]


@pytest.mark.asyncio
async def test_set_model_alias_with_confirm_dry_runs_then_writes(eda_mcp_server):
    mock_fn = AsyncMock(side_effect=[
        _alias_result(warnings=[_COLUMNS_CHANGED], dry_run=True),
        _alias_result(warnings=[_COLUMNS_CHANGED]),
    ])
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn), \
         patch.object(_eda_mod, "_UI_BASE_URL", "https://ui.example.com"):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("set_model_alias", {
                **_ALIAS_ARGS, "confirm": True, "expected_current_model_version_id": "mv_3",
            })

    assert not result.is_error
    assert mock_fn.call_count == 2
    assert mock_fn.call_args_list[0].kwargs["dry_run"] is True
    assert "expected_model_version_id" not in mock_fn.call_args_list[0].kwargs
    assert "dry_run" not in mock_fn.call_args_list[1].kwargs
    assert mock_fn.call_args_list[1].args == ("proj_1", "m_1", "production", "mv_4")
    # The server re-checks the approved state when it writes.
    assert mock_fn.call_args_list[1].kwargs["expected_model_version_id"] == "mv_3"
    assert result.data["modelVersionId"] == "mv_4"
    assert result.data["previousModelVersionId"] == "mv_3"
    assert "needs_confirmation" not in result.data
    assert result.data["ui_url"] == "https://ui.example.com/projects/proj_1/models/m_1?version=4"


@pytest.mark.asyncio
async def test_set_model_alias_without_warnings_writes_after_the_dry_run(eda_mcp_server):
    mock_fn = AsyncMock(side_effect=[_alias_result(dry_run=True), _alias_result()])
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("set_model_alias", _ALIAS_ARGS)

    assert not result.is_error
    assert mock_fn.call_count == 2
    assert mock_fn.call_args_list[0].kwargs["dry_run"] is True
    assert "dry_run" not in mock_fn.call_args_list[1].kwargs
    # Even unconfirmed, the write only lands if the alias is still where the check saw it.
    assert mock_fn.call_args_list[1].kwargs["expected_model_version_id"] == "mv_3"
    assert result.data["dryRun"] is False
    assert result.data["version"] == 4


@pytest.mark.parametrize("expected", ["", "   "])
@pytest.mark.asyncio
async def test_set_model_alias_confirm_without_expected_id_raises_and_writes_nothing(
    eda_mcp_server, expected,
):
    mock_fn = AsyncMock(return_value=_alias_result(warnings=[_COLUMNS_CHANGED], dry_run=True))
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool(
                "set_model_alias",
                {**_ALIAS_ARGS, "confirm": True, "expected_current_model_version_id": expected},
                raise_on_error=False,
            )

    assert result.is_error
    text = result.content[0].text
    assert "expected_current_model_version_id" in text
    assert "without confirm first" in text
    # The no-confirm call is not a harmless lookup: without warnings it moves the alias.
    assert "performs the move directly" in text
    assert "Call set_model_alias without confirm to get it" not in text
    mock_fn.assert_not_called()


@pytest.mark.asyncio
async def test_set_model_alias_confirm_with_stale_expected_id_asks_again_and_writes_nothing(
    eda_mcp_server,
):
    # The user approved moving production off mv_3, but it now points at mv_5.
    moved = {**_alias_result(warnings=[_COLUMNS_CHANGED], dry_run=True),
             "currentModelVersionId": "mv_5", "previousModelVersionId": "mv_5"}
    mock_fn = AsyncMock(return_value=moved)
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("set_model_alias", {
                **_ALIAS_ARGS, "confirm": True, "expected_current_model_version_id": "mv_3",
            })

    assert not result.is_error
    mock_fn.assert_called_once()
    assert mock_fn.call_args.kwargs["dry_run"] is True
    data = result.data
    assert data["needs_confirmation"] is True
    assert data["current_model_version_id"] == "mv_5"
    assert data["expected_current_model_version_id"] == "mv_5"
    assert data["warnings"] == [_COLUMNS_CHANGED]
    assert "moved since the user approved" in data["next_steps"]
    assert "expected_current_model_version_id='mv_5'" in data["next_steps"]
    assert "Nothing was changed" in data["next_steps"]


@pytest.mark.asyncio
async def test_set_model_alias_new_alias_round_trips_none_as_null(eda_mcp_server):
    unknown = {"code": "TRAINING_COLUMNS_UNKNOWN", "message": "Training columns are not recorded."}
    new_alias = {**_alias_result(warnings=[unknown], dry_run=True),
                 "currentModelVersionId": None, "previousModelVersionId": None}
    mock_fn = AsyncMock(side_effect=[new_alias, new_alias, _alias_result(warnings=[unknown])])
    with patch("easydeploy_ai_mcp.server.api_client.set_model_alias", mock_fn):
        async with Client(eda_mcp_server) as client:
            first = await client.call_tool("set_model_alias", _ALIAS_ARGS)
            token = first.data["expected_current_model_version_id"]
            second = await client.call_tool("set_model_alias", {
                **_ALIAS_ARGS, "confirm": True, "expected_current_model_version_id": token,
            })

    assert first.data["needs_confirmation"] is True
    assert first.data["current_model_version_id"] is None
    assert token == "none"
    assert "expected_current_model_version_id='none'" in first.data["next_steps"]
    assert not second.is_error and "needs_confirmation" not in second.data
    assert mock_fn.call_count == 3
    # Passed to the API as None, which it sends as JSON null: "expect no alias".
    assert mock_fn.call_args_list[2].kwargs["expected_model_version_id"] is None


@pytest.mark.asyncio
async def test_set_model_alias_surfaces_the_apis_409_message(eda_mcp_server):
    url = f"{BASE}/projects/proj_1/models/m_1/aliases/production"
    checked = httpx.Response(
        200, request=httpx.Request("PUT", url), json={"data": _alias_result(dry_run=True)},
    )
    conflict = _error_response(
        409, "PUT", url,
        json={"error": {"code": "ALIAS_MOVED", "message": "Alias production now points to mv_5."}},
    )
    mock_client = _capturing_client(checked)
    mock_client.put = AsyncMock(side_effect=[checked, conflict])
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        async with Client(eda_mcp_server) as client:
            result = await client.call_tool("set_model_alias", _ALIAS_ARGS, raise_on_error=False)

    assert result.is_error
    text = result.content[0].text
    assert "409" in text and "Alias production now points to mv_5." in text
    assert mock_client.put.call_args_list[1].kwargs["json"] == {
        "modelVersionId": "mv_4", "expectedModelVersionId": "mv_3",
    }


@pytest.mark.asyncio
async def test_set_model_alias_description_covers_scope_and_confirmation(eda_mcp_server):
    async with Client(eda_mcp_server) as client:
        tools = await client.list_tools()
    tool = next(t for t in tools if t.name == "set_model_alias")
    desc = " ".join(tool.description.split())
    for phrase in ("INSUFFICIENT_SCOPE", "full-scope API key", "``confirm=true``",
                   "TRAINING_COLUMNS_CHANGED", "TARGET_FEATURE_CHANGED",
                   "TRAINING_COLUMNS_UNKNOWN", "``latest`` is reserved", "409",
                   "``expected_current_model_version_id``"):
        assert phrase in desc, phrase
    assert tool.inputSchema["properties"]["confirm"]["default"] is False
    expected = tool.inputSchema["properties"]["expected_current_model_version_id"]
    assert expected["default"] == ""
    assert "'none' for a new alias" in expected["description"]
    assert "needs_confirmation again" in expected["description"]
    assert tool.inputSchema["required"] == ["project_id", "model_id", "alias", "model_version_id"]


def _capturing_client(response: httpx.Response):
    mock_client = _fake_client(response)
    mock_client.put = AsyncMock(return_value=response)
    mock_client.delete = AsyncMock(return_value=response)
    return mock_client


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.asyncio
async def test_api_client_set_model_alias_puts_and_sends_dry_run_only_when_asked(dry_run):
    from easydeploy_ai_mcp import api_client

    url = f"{BASE}/projects/p1/models/m1/aliases/production"
    response = httpx.Response(200, request=httpx.Request("PUT", url), json={"data": _alias_result()})
    mock_client = _capturing_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        out = await api_client.set_model_alias(
            "p1", "m1", "production", "mv_4", dry_run=dry_run, api_key=API_KEY, base_url=BASE,
        )

    assert out["modelVersionId"] == "mv_4"
    args, kwargs = mock_client.put.call_args
    assert args[0] == url
    assert kwargs["json"] == {"modelVersionId": "mv_4"}
    assert kwargs["params"] == ({"dryRun": "true"} if dry_run else None)


@pytest.mark.parametrize("expected,wire", [("mv_3", b'"mv_3"'), (None, b"null")])
@pytest.mark.asyncio
async def test_api_client_set_model_alias_sends_expected_model_version_id(expected, wire):
    from easydeploy_ai_mcp import api_client

    url = f"{BASE}/projects/p1/models/m1/aliases/production"
    response = httpx.Response(200, request=httpx.Request("PUT", url), json={"data": _alias_result()})
    mock_client = _capturing_client(response)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=mock_client):
        await api_client.set_model_alias(
            "p1", "m1", "production", "mv_4", expected_model_version_id=expected,
            api_key=API_KEY, base_url=BASE,
        )

    sent = mock_client.put.call_args.kwargs["json"]
    assert sent == {"modelVersionId": "mv_4", "expectedModelVersionId": expected}
    body = httpx.Request("PUT", url, json=sent).content
    assert b'"expectedModelVersionId":' + wire in body.replace(b" ", b"")


@pytest.mark.asyncio
async def test_api_client_list_and_delete_model_alias_paths():
    from easydeploy_ai_mcp import api_client

    list_url = f"{BASE}/projects/p1/models/m1/aliases"
    listed = httpx.Response(200, request=httpx.Request("GET", list_url), json={"data": [], "meta": {}})
    list_client = _capturing_client(listed)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=list_client):
        assert await api_client.list_model_aliases("p1", "m1", api_key=API_KEY, base_url=BASE) == []
    assert list_client.get.call_args[0][0] == list_url

    deleted = httpx.Response(
        200, request=httpx.Request("DELETE", f"{list_url}/staging"),
        json={"data": {"alias": "staging", "modelId": "m1", "modelVersionId": "mv_2"}},
    )
    delete_client = _capturing_client(deleted)
    with patch("easydeploy_ai_mcp.api_client._secure_client", return_value=delete_client):
        out = await api_client.delete_model_alias("p1", "m1", "staging", api_key=API_KEY, base_url=BASE)
    assert out["alias"] == "staging"
    assert delete_client.delete.call_args[0][0] == f"{list_url}/staging"


@pytest.mark.parametrize("bad", ["../api-keys", "prod/x", "", "a b", "x?y"])
@pytest.mark.asyncio
async def test_api_client_alias_is_checked_before_any_request(bad):
    from easydeploy_ai_mcp import api_client

    with patch("easydeploy_ai_mcp.api_client._secure_client") as secure:
        with pytest.raises(ValueError, match="alias must be 1-128 letters"):
            await api_client.set_model_alias("p1", "m1", bad, "mv_1", api_key=API_KEY, base_url=BASE)
        with pytest.raises(ValueError, match="alias must be 1-128 letters"):
            await api_client.delete_model_alias("p1", "m1", bad, api_key=API_KEY, base_url=BASE)
    secure.assert_not_called()


def test_api_error_for_insufficient_scope_says_a_full_scope_key_is_needed():
    from easydeploy_ai_mcp import api_client

    response = _error_response(
        403, "PUT", f"{BASE}/projects/p1/models/m1/aliases/production",
        json={"error": {"code": "INSUFFICIENT_SCOPE", "message": "This API key cannot do that."}},
    )
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response)
    text = str(caught.value)
    assert "INSUFFICIENT_SCOPE | This API key cannot do that." in text
    assert "predict-only scope" in text and "full-scope API key" in text
    assert "it can read, upload scoring data and run predictions" in text
    assert "cannot train, change models or move a model alias" in text
    assert "Account > API Keys" in text


def test_api_error_404_names_the_alias():
    from easydeploy_ai_mcp import api_client

    response = _error_response(404, "DELETE", f"{BASE}/projects/p1/models/m1/aliases/staging")
    with pytest.raises(api_client.EasyDeployAPIError) as caught:
        api_client._raise_for_status(response)
    assert "alias 'staging'" in str(caught.value)


def test_api_client_has_no_deploy_endpoint():
    from easydeploy_ai_mcp import api_client

    assert not hasattr(api_client, "deploy_endpoint")
