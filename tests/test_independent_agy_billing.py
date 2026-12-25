"""Independent native Agy plan billing controls; synthetic executable/account only."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness import lane_agent

H = Path(__file__).resolve().parents[1] / "harness"
SUMMARY = "agy-native-signed-in:billing-entitlement-unknown"
ROUTES = (
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "AGY_ADC_AUTH", "GOOGLE_GEMINI_BASE_URL",
    "AGY_LLM_GATEWAY_URL", "AGY_LLM_GATEWAY_API_KEY", "AGY_LLM_GATEWAY_WIRE_PROTOCOL",
    "AGY_LLM_GATEWAY_HEADERS", "AGY_LLM_GATEWAY_MODELS", "AGY_LLM_GATEWAY_TIER_FLASH_LITE",
    "AGY_LLM_GATEWAY_TIER_FLASH", "AGY_LLM_GATEWAY_TIER_PRO", "AGY_LLM_GATEWAY_CA_CERT",
    "AGY_LLM_GATEWAY_CLIENT_CERT", "AGY_LLM_GATEWAY_CLIENT_KEY", "AGY_LLM_GATEWAY_PROXY_URL",
    "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_QUOTA_PROJECT", "GOOGLE_CLOUD_LOCATION",
    "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE",
)
MARKER = "SYNTHETIC-PRIVATE-FIXTURE-NOT-A-KEY"
SID = "12345678-1234-4234-8234-123456789abc"


FAKE = r"""
import json, os, pathlib, sys
folder = pathlib.Path(__file__).parent
args = sys.argv[1:]
def record(**entry):
    with (folder/"calls.jsonl").open("a") as handle:
        handle.write(json.dumps(entry) + "\n")
record(argv=args,cwd=os.getcwd(),keys=[k for k in ROUTES if k in os.environ],
       proxy="HTTP_PROXY" in os.environ, ca="SSL_CERT_FILE" in os.environ,
       home=os.environ.get("HOME"),gemini_home=os.environ.get("GEMINI_HOME"))
if args == ["login","--status"]:
    if (folder/"signed-out").exists():
        print("synthetic signed-out "+MARKER,file=sys.stderr);sys.exit(1)
    print("synthetic native account "+MARKER);sys.exit(0)
if args == ["models"]:
    print("gemini-fixture\tFixture model");sys.exit(0)
if args == ["--version"]:
    print("1.6.4-fixture");sys.exit(0)
if args == ["--help"]:
    print("acp --sandbox --model --new-project --prompt-interactive --add-dir");sys.exit(0)
if args and args[0]=="acp":
    for line in sys.stdin:
        frame=json.loads(line);m=frame.get("method");record(method=m)
        if "id" not in frame:continue
        if m=="initialize":
            result={"protocolVersion":1,"agentInfo":{"name":"synthetic","version":"1"},
                    "agentCapabilities":{"loadSession":True,"sessionCapabilities":{"resume":{}}}}
        elif m=="session/new":result={"sessionId":SID}
        elif m=="session/prompt":result={"stopReason":"end_turn"}
        else: sys.exit(2)
        print(json.dumps({"jsonrpc":"2.0","id":frame["id"],"result":result}),flush=True)
        if m=="session/prompt":break
    sys.exit(0)
sys.exit(19)
"""


class Fixture:
    def __init__(self, root: Path):
        self.home = root / "home"
        self.home.mkdir(parents=True)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.bin = root / "bin"
        self.bin.mkdir()
        self.executable = self.bin / "agy"
        self.executable.write_text(
            f"#!{sys.executable}\nROUTES={ROUTES!r}\nMARKER={MARKER!r}\nSID={SID!r}\n" + FAKE
        )
        self.executable.chmod(0o755)
        self.env = {
            "HOME": str(self.home), "PATH": str(self.bin)+":/usr/bin:/bin:/usr/sbin:/sbin",
            "FACTORY_PYTHON": sys.executable, "HTTP_PROXY": "http://fixture.invalid:123",
            "SSL_CERT_FILE": str(root / "synthetic-ca"), "PYTHONNOUSERSITE": "1",
        }
        self.root = root

    def calls(self):
        path = self.bin / "calls.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def preflight(self, model="", billing="plan", extra=None, **kwargs):
        return lane_agent.preflight(
            "agy", environ={**self.env, **(extra or {})}, model=model,
            executable=str(self.executable), cwd=self.workspace, billing=billing, **kwargs,
        )

    def direct(self, mode="probe", extra=None):
        command = [sys.executable, str(H / "protocol_host.py"), mode, "--protocol", "acp",
                   "--record", str(self.root / (mode+"-host.json")), "--workspace",
                   str(self.workspace)]
        if mode == "run":
            command += ["--journal", str(self.root/"journal.jsonl"), "--message",
                        "fixture-only synthetic prompt"]
        command += ["--", str(self.executable), "acp"]
        return subprocess.run(command, cwd=self.workspace, env={**self.env, **(extra or {})},
                              capture_output=True, text=True, timeout=10, check=False)

    def settings(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        return path


def test_native_login_status_is_auth_not_catalog_or_verified_entitlement(tmp_path):
    f = Fixture(tmp_path)
    assert f.preflight() == SUMMARY
    assert [x["argv"] for x in f.calls()] == [["login", "--status"]]
    assert f.calls()[0]["cwd"] == str(f.workspace)
    assert MARKER not in SUMMARY
    assert f.preflight("gemini-fixture") == SUMMARY
    assert [x["argv"] for x in f.calls()][1:] == [["login", "--status"], ["models"]]


def test_signed_out_and_exact_missing_model_cannot_fallback(tmp_path):
    f = Fixture(tmp_path)
    (f.bin/"signed-out").touch()
    with pytest.raises(lane_agent.PreflightRefused) as rejected:
        f.preflight("gemini-fixture")
    assert MARKER not in str(rejected.value)
    assert [x["argv"] for x in f.calls()] == [["login", "--status"]]
    (f.bin/"signed-out").unlink()
    with pytest.raises(lane_agent.PreflightRefused) as rejected:
        f.preflight("gemini-absent")
    assert "gemini-absent" in str(rejected.value)
    assert [x["argv"] for x in f.calls()][1:] == [["login", "--status"], ["models"]]


def test_ambient_route_names_withheld_from_status_catalog(tmp_path):
    f = Fixture(tmp_path)
    synthetic = dict.fromkeys(ROUTES, MARKER)
    assert f.preflight("gemini-fixture", extra=synthetic) == SUMMARY
    spawns = f.calls()
    assert [r["argv"] for r in spawns] == [["login", "--status"], ["models"]]
    for r in spawns:
        assert r["keys"] == []
        assert r["proxy"] and r["ca"]
        assert r["home"] == str(f.home)


@pytest.mark.parametrize("mode", ["probe", "run"])
def test_direct_host_uses_same_plan_route_without_real_provider(tmp_path,mode):
    f = Fixture(tmp_path)
    result = f.direct(mode, extra=dict.fromkeys(ROUTES, MARKER))
    assert result.returncode == 0, result.stdout + result.stderr
    if mode=="probe":
        assert json.loads(result.stdout)["prompts_sent"] == 0
    else:
        assert "turn end_turn" in result.stdout
    spawns = [r for r in f.calls() if "argv" in r]
    assert [r["argv"] for r in spawns] == [["acp"]]
    assert spawns[0]["keys"] == []
    assert spawns[0]["proxy"] and spawns[0]["ca"]
    assert spawns[0]["home"] == str(f.home)
    assert MARKER not in result.stdout + result.stderr


@pytest.mark.parametrize("routing", [
    (".gemini/antigravity-cli/settings.json", {"modelProvider": "gemini", "secret": MARKER}),
    (".gemini/config/config.json", {"userSettings": {"enableAdc": True}, "secret": MARKER}),
    (".gemini/config/config.json", {"gateway": {"url": "https://fixture.invalid"},
                                  "other": MARKER}),
    (".gemini/antigravity-acp/settings.json", {"auth": {"type": "gateway", "apiKey": MARKER}}),
])
@pytest.mark.parametrize("surface", ["preflight", "probe", "run"])
def test_explicit_documented_routing_refuses_before_provider_and_keeps_files(
    tmp_path, routing, surface,
):
    f = Fixture(tmp_path)
    path = f.settings(*routing)
    original = path.read_bytes()
    if surface == "preflight":
        with pytest.raises(lane_agent.PreflightRefused) as denied:
            f.preflight()
        assert MARKER not in str(denied.value)
    else:
        result = f.direct(surface)
        assert result.returncode != 0
        assert MARKER not in result.stdout + result.stderr
    assert f.calls() == []
    assert path.read_bytes() == original


def test_benign_config_and_missing_entitlement_remain_unknown(tmp_path):
    f = Fixture(tmp_path)
    path = f.settings(".gemini/antigravity-cli/settings.json",
                      {"modelProvider":"native","irrelevant":MARKER})
    original = path.read_bytes()
    assert f.preflight() == SUMMARY
    assert f.calls()[0]["argv"] == ["login","--status"]
    assert path.read_bytes() == original
    with pytest.raises((lane_agent.PreflightRefused, ValueError)):
        f.preflight(billing="metered")
    assert len(f.calls()) == 1


def test_explicit_lane_env_file_route_refused_by_name_before_process(tmp_path):
    f = Fixture(tmp_path)
    env_file=tmp_path/"lane.env"
    env_file.write_text("AGY_LLM_GATEWAY_URL=https://fixture.invalid/"+MARKER+"\n")
    env_file.chmod(0o600)
    prompt=tmp_path/"prompt"
    prompt.write_text("fixture-only")
    folder=tmp_path/"tmux-lanes"
    folder.mkdir()
    args=[sys.executable,str(H/"lane_agent.py"),"run","--slot","coder",
          "--log",str(folder/"coder-log"),"--exits",str(folder/"coder-exits.jsonl"),
          "--prompt-arg",str(prompt),"--session-agent","agy","--plan-only",
          "--session-file",str(folder/"coder-thread-id"),"--persistent",
          "--run-root",str(tmp_path),
          "--env-file",str(env_file),"--",str(f.executable)]
    r=subprocess.run(args,cwd=f.workspace,env=f.env,capture_output=True,text=True,
                     timeout=10,check=False)
    assert r.returncode!=0
    assert "AGY_LLM_GATEWAY_URL" in r.stdout+r.stderr
    assert MARKER not in r.stdout+r.stderr
    assert f.calls()==[]


def test_native_status_timeout_never_falls_back_to_catalog(tmp_path):
    f = Fixture(tmp_path)
    calls = []
    def timeout(argv, **_kwargs):
        calls.append(list(argv))
        raise subprocess.TimeoutExpired(argv, 0.1)
    with pytest.raises(lane_agent.PreflightRefused):
        f.preflight(model="gemini-fixture", runner=timeout)
    assert len(calls)==1
    assert calls[0][-2:]==["login","--status"]
    assert not f.calls()
