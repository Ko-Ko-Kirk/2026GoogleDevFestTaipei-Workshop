"""Single-project lifecycle for the fixed, synthetic Taipei demo."""

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from functools import lru_cache

from google.auth.credentials import Credentials

STATE = Path(".state/cloud-state.json")
OPERATOR = Path(".state/operator.json")
REGION = "us-central1"
APIS = [
    s + ".googleapis.com"
    for s in "run artifactregistry aiplatform modelarmor storage iam iamcredentials logging monitoring cloudtrace telemetry cloudresourcemanager".split()
]


class Blocked(RuntimeError):
    pass


def require(ok, msg):
    if not ok:
        raise Blocked(msg)


def save_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def select(config):
    project, account = config["project"], config["account"]
    require(re.fullmatch("[a-z][a-z0-9-]{4,28}[a-z0-9]", project), "請指定 project ID")
    require(re.fullmatch(r"[\w.+-]+@[\w.-]+\.[\w-]+", account), "請指定 gcloud 登入帳號")
    require(config["region"] == REGION and config["venue"] == "taipei", "環境不符")
    guard = Path.home() / ".local/libexec/koko-gcp-guard.py"
    if guard.exists():
        for cmd in ("gcloud", "gsutil", "bq"):
            require(Path(shutil.which(cmd) or "").resolve() == guard.resolve(), "請先檢查 gcloud guard")
    for key in list(os.environ):
        if key.startswith(("GOOGLE_", "GCLOUD_", "GEMINI_", "LANGSMITH_", "LANGCHAIN_", "OTEL_")) or (
            key.startswith("CLOUDSDK_") and key not in ("CLOUDSDK_ACTIVE_CONFIG_NAME", "CLOUDSDK_CONFIG")
        ):
            del os.environ[key]
    os.environ.update(
        CLOUDSDK_CORE_ACCOUNT=account,
        CLOUDSDK_CORE_PROJECT=project,
        CLOUDSDK_BILLING_QUOTA_PROJECT=project,
        GOOGLE_CLOUD_PROJECT=project,
        GOOGLE_CLOUD_QUOTA_PROJECT=project,
        CLOUDSDK_CORE_DISABLE_PROMPTS="1",
        CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK="true",
    )
    return config


class Operator(Credentials):
    def refresh(self, request):
        self.token = subprocess.run(
            [
                "gcloud",
                "auth",
                "print-access-token",
                "--account=" + os.environ["CLOUDSDK_CORE_ACCOUNT"],
                "--project=" + os.environ["CLOUDSDK_CORE_PROJECT"],
                "--billing-project=" + os.environ["CLOUDSDK_CORE_PROJECT"],
                "--quiet",
            ],
            text=True,
            check=True,
            capture_output=True,
            timeout=40,
        ).stdout.strip()


@lru_cache(maxsize=1)
def credentials():
    return Operator()


def owned(actual: dict, owner: str, resource: str):
    labels = actual.get("labels", actual.get("metadata", {}).get("labels", {}))
    if labels.get("devfest-owner") != owner:
        raise Blocked(f"Ownership mismatch; refusing to modify {resource}")


class Cloud:
    def __init__(self, config: dict | None = None, state_path: Path = STATE):
        self.config = select(config or json.loads(OPERATOR.read_text()))
        self.path = state_path
        self.state = json.loads(state_path.read_text()) if state_path.exists() else None
        if self.state and self.state["operator"] != self.config:
            if not self.state.get("cleaned"):
                raise Blocked("Active state belongs to a different account/project/venue")
            archive = state_path.with_name(f"cloud-state-{self.state['owner']}.cleaned.json")
            save_json(archive, self.state)
            # A cleaned state may be replaced on setup, but is never retargeted for cleanup.
            self.state = None

        if self.state:
            self.validate_targets()

    def validate_targets(self):
        st = self.state
        expected = self.initial_state(st["owner"])
        for key in (
            "prefix",
            "operator",
            "service",
            "bucket",
            "repository",
            "role_id",
            "agent_sa",
            "server_sa",
            "template",
        ):
            require(st[key] == expected[key], "部署清單的資源不符，停止操作")
        allowed = {
            "member": "serviceAccount:" + expected["agent_sa"],
            "role": f"projects/{self.config['project']}/roles/{expected['role_id']}",
        }
        require(all(b == allowed for b in st["project_bindings"]), "IAM 清單與本場部署不符")

    def gcloud(self, args: list[str], missing_ok=False, timeout=120):
        command = [
            "gcloud",
            *args,
            f"--project={self.config['project']}",
            f"--account={self.config['account']}",
            "--quiet",
            "--format=json",
            "--billing-project=" + self.config["project"],
        ]
        environment = os.environ.copy()
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=environment)
        if result.returncode:
            if missing_ok and re.search(
                r"(?i)NOT_FOUND|not found|does not exist|could not be found|Cannot find service \[",
                result.stderr,
            ):
                return None
            # Arguments never include secret values. Do not print SDK stdout on failure.
            raise RuntimeError(f"gcloud {' '.join(args[:3])} failed: {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def save(self):
        save_json(self.path, self.state)

    def preflight(self):
        cfg = self.gcloud(["config", "list"])
        require(
            cfg["core"]["account"] == self.config["account"]
            and cfg["core"]["project"] == self.config["project"]
            and cfg["billing"]["quota_project"] == self.config["project"]
            and not any(
                cfg.get("auth", {}).get(k)
                for k in ("impersonate_service_account", "access_token_file", "credential_file_override")
            )
            and not cfg.get("api_endpoint_overrides"),
            "gcloud 身分或端點與指定設定不符",
        )
        project = self.gcloud(["projects", "describe", self.config["project"]])
        require(
            project["lifecycleState"] == "ACTIVE" and project["projectId"] == self.config["project"],
            "專案不符",
        )
        return project

    def initialize(self, owner=None):
        if self.state and self.state.get("cleaned"):
            archive = self.path.with_name(f"cloud-state-{self.state['owner']}.cleaned.json")
            save_json(archive, self.state)
            self.state = None
        if self.state is None:
            owner = owner or uuid.uuid4().hex
            self.state = self.initial_state(owner)
            self.save()

    def initial_state(self, owner):
        require(re.fullmatch("[a-f0-9]{32}", owner), "部署識別碼無效")
        prefix = f"df-{self.config['venue']}-{owner[:8]}"
        project = self.config["project"]
        return {
            "format": 1,
            "operator": self.config,
            "owner": owner,
            "prefix": prefix,
            "bucket": f"{project}-{prefix}",
            "repository": prefix,
            "service": prefix,
            "server_sa": f"{prefix}-mcp@{project}.iam.gserviceaccount.com",
            "agent_sa": f"{prefix}-agent@{project}.iam.gserviceaccount.com",
            "role_id": f"devfest_armor_{owner[:8]}",
            "template": f"projects/{project}/locations/{self.config['region']}/templates/{prefix}",
            "planned": [],
            "project_bindings": [],
            "runtime_requested": False,
        }

    def plan(self, kind: str):
        if kind not in self.state["planned"]:
            self.state["planned"].append(kind)
            self.save()

    @property
    def labels(self):
        return {
            "devfest-owner": self.state["owner"],
            "devfest-venue": "taipei",
            "workshop": "taipei-hydrogen",
        }

    def bucket(self):
        from google.cloud import storage

        return storage.Client(project=self.config["project"], credentials=credentials()).bucket(
            self.state["bucket"]
        )

    def armor(self):
        from google.api_core.client_options import ClientOptions
        from google.cloud import modelarmor_v1

        return modelarmor_v1.ModelArmorClient(
            transport="rest",
            credentials=credentials(),
            client_options=ClientOptions(
                api_endpoint=f"modelarmor.{self.config['region']}.rep.googleapis.com"
            ),
        )

    def account_absent(self, kind: str, *, after_delete=False):
        # IAM can return 403 on describe while a deleted account still appears in list.
        # Repeat only scoped reads. A denied or malformed list never proves absence.
        email = self.state[kind]
        delays = (0, 2, 4, 8) if after_delete else (0,)
        for delay in delays:
            if delay:
                time.sleep(delay)
            accounts = self.gcloud(["iam", "service-accounts", "list", f"--filter=email={email}"])
            require(isinstance(accounts, list), "無法查驗服務帳戶清單")
            if not accounts:
                return True
        return False

    def inspect(self, kind: str):
        from google.api_core.exceptions import NotFound

        state = self.state
        if kind in {"server_sa", "agent_sa"}:
            try:
                value = self.gcloud(["iam", "service-accounts", "describe", state[kind]], missing_ok=True)
            except RuntimeError as exc:
                if "PERMISSION_DENIED" not in str(exc):
                    raise
                # IAM may hide a deleted account behind a 403. Only a successful,
                # explicitly project-scoped listing can establish absence.
                if not self.account_absent(kind):
                    raise
                return None
            if value is not None and value.get("description") != f"devfest-owner:{state['owner']}":
                raise Blocked("Service account ownership mismatch")
            return value
        if kind == "role":
            value = self.gcloud(["iam", "roles", "describe", state["role_id"]], missing_ok=True)
            if value and value.get("deleted"):
                return None
            if value is not None and value.get("description") != f"devfest-owner:{state['owner']}":
                raise Blocked("Custom role ownership mismatch")
            return value
        if kind == "repository":
            value = self.gcloud(
                [
                    "artifacts",
                    "repositories",
                    "describe",
                    state[kind],
                    f"--location={self.config['region']}",
                ],
                missing_ok=True,
            )
        elif kind == "service":
            value = self.gcloud(
                ["run", "services", "describe", state[kind], f"--region={self.config['region']}"],
                missing_ok=True,
            )
        elif kind == "bucket":
            bucket = self.bucket()
            try:
                bucket.reload(timeout=30)
            except NotFound:
                return None
            value = {"labels": bucket.labels}
        elif kind == "template":
            try:
                template = self.armor().get_template(name=state["template"], retry=None, timeout=30)
                value = {"labels": dict(template.labels)}
            except NotFound:
                return None
        else:
            raise ValueError(kind)
        if value is not None:
            owned(value, state["owner"], kind)
        return value

    def ensure(self, kind: str, create):
        # A recorded intent plus remote owner label permits recovery after an uncertain API result.
        exists = self.inspect(kind)
        if exists is None:
            print("建立", kind, flush=True)
            self.plan(kind)
            create()
            for attempt in range(6):
                if self.inspect(kind) is not None:
                    break
                if attempt == 5:
                    raise RuntimeError(f"Resource creation was not confirmed: {kind}")
                time.sleep(2)  # Read-only confirmation; never repeat an uncertain create.
        elif kind not in self.state["planned"]:
            raise Blocked(f"Untracked resource collision: {kind}")

    def project_binding(self, role: str):
        member = f"serviceAccount:{self.state['agent_sa']}"
        binding = {"member": member, "role": role}
        if binding not in self.state["project_bindings"]:
            self.state["project_bindings"].append(binding)
            self.save()
        self.gcloud(
            [
                "projects",
                "add-iam-policy-binding",
                self.config["project"],
                f"--member={member}",
                f"--role={role}",
                "--condition=None",
            ]
        )

    def binding_members(self, binding: dict, policy: dict) -> list[str]:
        expected = binding["member"]
        return [
            member
            for row in policy.get("bindings", [])
            if row.get("role") == binding["role"] and not row.get("condition")
            for member in row.get("members", [])
            if member == expected or member.startswith(f"deleted:{expected}?uid=")
        ]

    def setup(self):
        project = self.preflight()
        require(
            self.gcloud(["billing", "projects", "describe", self.config["project"]]).get("billingEnabled"),
            "此專案未啟用計費，請先檢查設定。",
        )
        if not self.state or self.state.get("cleaned"):
            require(not self.services(), "已有部署，請改用 connect")
        subprocess.run(["docker", "info", "--format", "{{.OSType}}"], check=True, timeout=20)
        self.initialize()
        state, region = self.state, REGION
        state["project_number"] = str(project["projectNumber"])
        self.save()
        print("部署", state["prefix"], "→", self.config["project"])
        enabled = {s["config"]["name"] for s in self.gcloud(["services", "list", "--enabled"])}
        needed = sorted(set(APIS) - enabled)
        if needed:
            self.gcloud(["services", "enable", *needed], timeout=300)
        for kind in ("server_sa", "agent_sa"):
            self.ensure(
                kind,
                lambda kind=kind: self.gcloud(
                    [
                        "iam",
                        "service-accounts",
                        "create",
                        state[kind].split("@")[0],
                        f"--description=devfest-owner:{state['owner']}",
                        f"--display-name=DevFest {self.config['venue']} {kind}",
                    ]
                ),
            )

        def create_bucket():
            from google.cloud import storage

            bucket = self.bucket()
            bucket.labels = self.labels
            bucket.iam_configuration.uniform_bucket_level_access_enabled = True
            bucket.iam_configuration.public_access_prevention = "enforced"
            bucket.soft_delete_policy.retention_duration_seconds = 0
            bucket.versioning_enabled = False
            bucket.lifecycle_rules = [
                {"action": {"type": "Delete"}, "condition": {"age": 2, "matchesPrefix": ["receipts/"]}}
            ]
            storage.Client(project=self.config["project"], credentials=credentials()).create_bucket(
                bucket, location=region, timeout=30
            )

        self.ensure("bucket", create_bucket)
        bucket = self.bucket()
        policy = bucket.get_iam_policy(requested_policy_version=3)
        policy.version = 3

        # The MCP identity can only create an immutable synthetic receipt.
        for who, prefix in [("server_sa", "receipts/"), ("agent_sa", "requests/")]:
            binding = {
                "role": "roles/storage.objectCreator",
                "members": {f"serviceAccount:{state[who]}"},
                "condition": {
                    "title": who + "-append-only",
                    "expression": f"resource.name.startsWith('projects/_/buckets/{state['bucket']}/objects/{prefix}')",
                },
            }
            if binding not in policy.bindings:
                policy.bindings.append(binding)
        bucket.set_iam_policy(policy)
        self.ensure(
            "repository",
            lambda: self.gcloud(
                [
                    "artifacts",
                    "repositories",
                    "create",
                    state["repository"],
                    "--repository-format=docker",
                    f"--location={region}",
                    "--labels=" + ",".join(f"{k}={v}" for k, v in self.labels.items()),
                ]
            ),
        )
        self.ensure(
            "role",
            lambda: self.gcloud(
                [
                    "iam",
                    "roles",
                    "create",
                    state["role_id"],
                    "--title=DevFest bounded Armor scans",
                    f"--description=devfest-owner:{state['owner']}",
                    "--stage=GA",
                    "--permissions=serviceusage.services.use,modelarmor.templates.useToSanitizeUserPrompt,aiplatform.endpoints.predict,logging.logEntries.create",
                ]
            ),
        )
        self.project_binding(f"projects/{self.config['project']}/roles/{state['role_id']}")

        re_agent = f"service-{state['project_number']}@gcp-sa-aiplatform-re.iam.gserviceaccount.com"
        for member, role in [
            (f"serviceAccount:{re_agent}", "roles/iam.serviceAccountTokenCreator"),
            (f"user:{self.config['account']}", "roles/iam.serviceAccountUser"),
        ]:
            self.gcloud(
                [
                    "iam",
                    "service-accounts",
                    "add-iam-policy-binding",
                    state["agent_sa"],
                    "--member=" + member,
                    "--role=" + role,
                    "--condition=None",
                ]
            )

        def create_template():
            from google.cloud import modelarmor_v1

            self.armor().create_template(
                request={
                    "parent": f"projects/{self.config['project']}/locations/{region}",
                    "template_id": state["prefix"],
                    "template": modelarmor_v1.Template(
                        labels=self.labels,
                        filter_config={
                            "pi_and_jailbreak_filter_settings": {
                                "filter_enforcement": "ENABLED",
                                "confidence_level": "LOW_AND_ABOVE",
                            }
                        },
                        template_metadata={
                            "ignore_partial_invocation_failures": False,
                            "log_sanitize_operations": False,
                        },
                    ),
                },
                retry=None,
                timeout=30,
            )

        self.ensure("template", create_template)

        print("IAM、收據儲存區、Artifact Registry、Model Armor 範本已就緒。")

    def deploy(self):
        if not self.state or not all(
            kind in self.state["planned"]
            for kind in ("bucket", "agent_sa", "server_sa", "repository", "template")
        ):
            raise Blocked("Run setup first")
        for kind in ("bucket", "agent_sa", "server_sa", "repository", "template"):
            if self.inspect(kind) is None:
                raise Blocked(f"Required resource missing: {kind}")
        state, region = self.state, self.config["region"]
        tag = f"{region}-docker.pkg.dev/{self.config['project']}/{state['repository']}/mcp:lab"
        subprocess.run(["docker", "build", "--platform=linux/amd64", "-t", tag, "."], check=True)
        size = subprocess.run(
            ["docker", "image", "inspect", tag, "--format={{.Size}}"],
            check=True,
            capture_output=True,
            text=True,
        )
        if int(size.stdout) > 400_000_000:
            raise Blocked("Image exceeds this rehearsal storage allowance; not uploaded")
        token = subprocess.run(
            [
                "gcloud",
                "auth",
                "print-access-token",
                f"--account={self.config['account']}",
                f"--project={self.config['project']}",
                "--billing-project=" + self.config["project"],
                "--quiet",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        with tempfile.TemporaryDirectory(prefix="devfest-docker-auth-") as directory:
            env = {**os.environ, "DOCKER_CONFIG": directory}
            subprocess.run(
                [
                    "docker",
                    "login",
                    "-u",
                    "oauth2accesstoken",
                    "--password-stdin",
                    f"https://{region}-docker.pkg.dev",
                ],
                input=token,
                text=True,
                capture_output=True,
                check=True,
                env=env,
            )
            subprocess.run(["docker", "push", tag], check=True, env=env)
        del token
        image = self.gcloud(["artifacts", "docker", "images", "describe", tag])
        digest = image["image_summary"]["digest"]
        state["image"] = tag.rsplit(":", 1)[0] + "@" + digest
        self.save()
        self.inspect("service")
        self.plan("service")
        env_path = Path(".state/cloud-run-env.json")

        save_json(env_path, {"LAB_PROJECT": self.config["project"], "LAB_BUCKET": state["bucket"]})
        self.gcloud(
            [
                "run",
                "deploy",
                state["service"],
                f"--region={region}",
                f"--image={state['image']}",
                f"--service-account={state['server_sa']}",
                "--no-allow-unauthenticated",
                "--min-instances=0",
                "--max-instances=1",
                "--cpu=1",
                "--memory=256Mi",
                "--concurrency=4",
                "--timeout=60",
                "--cpu-throttling",
                "--execution-environment=gen1",
                "--labels=" + ",".join(f"{k}={v}" for k, v in self.labels.items()),
                f"--env-vars-file={env_path}",
            ],
            timeout=900,
        )
        self.gcloud(
            [
                "run",
                "services",
                "add-iam-policy-binding",
                state["service"],
                f"--region={region}",
                f"--member=serviceAccount:{state['agent_sa']}",
                "--role=roles/run.invoker",
                "--condition=None",
            ]
        )
        deployed = self.inspect("service")
        state["endpoint"] = deployed["status"]["url"] + "/mcp"

        self.save()
        print("Cloud Run IAM 私有端點", state["endpoint"])

    def services(self):
        return self.gcloud(
            [
                "run",
                "services",
                "list",
                "--region=" + REGION,
                "--filter=metadata.labels.workshop=taipei-hydrogen",
            ]
        )

    def runtimes(self):
        import agentplatform

        return agentplatform.Client(
            project=self.config["project"], location=self.config["region"], credentials=credentials()
        ).runtimes

    def find_runtime(self):
        if not self.state.get("runtime_requested"):
            return None
        matches = []
        for runtime in self.runtimes().list():
            resource = runtime.api_resource
            if resource.labels and resource.labels.get("devfest-owner") == self.state["owner"]:
                matches.append(runtime)
        if len(matches) > 1:
            raise Blocked("Multiple runtimes share the owner ID; manual inspection required")
        if matches:
            require(
                not self.state.get("runtime") or self.state["runtime"] == matches[0].api_resource.name,
                "Agent Runtime 識別碼不符",
            )
            self.state["runtime"] = matches[0].api_resource.name
            self.save()
            return matches[0]
        return None

    def cleanup(self, apply=False):
        if self.state is None:
            print("No tracked resources; nothing to clean.")
            return
        # Dry-run prints the exact recorded targets, without modifying any remote state.
        print(
            json.dumps(
                {
                    "mode": "apply" if apply else "dry-run",
                    "project": self.config["project"],
                    "owner": self.state["owner"],
                    "resources": {
                        key: self.state.get(key)
                        for key in (
                            "runtime",
                            "service",
                            "template",
                            "repository",
                            "bucket",
                            "role_id",
                            "agent_sa",
                            "server_sa",
                        )
                    },
                },
                indent=2,
            )
        )
        if not apply:
            return
        runtime = self.find_runtime()
        if runtime:
            operation = self.runtimes().delete(name=runtime.api_resource.name, force=True)
            self.state["runtime_delete_operation"] = operation.name
            self.save()
            for attempt in range(24):
                if self.find_runtime() is None:
                    break
                if attempt == 23:
                    raise Blocked(
                        "Runtime deletion is still pending; dependencies retained. Repeat cleanup."
                    )
                time.sleep(5)
        region = self.config["region"]
        for kind in ("service", "template", "repository", "bucket"):
            if kind not in self.state["planned"] or self.inspect(kind) is None:
                continue
            if kind == "service":
                self.gcloud(
                    ["run", "services", "delete", self.state[kind], f"--region={region}"], timeout=300
                )
            elif kind == "template":
                self.armor().delete_template(name=self.state[kind], retry=None, timeout=30)
            elif kind == "repository":
                self.gcloud(
                    ["artifacts", "repositories", "delete", self.state[kind], f"--location={region}"],
                    timeout=300,
                )
            else:
                bucket = self.bucket()
                # Only this owned, isolated bucket; no project-wide or wildcard cleanup.
                blobs = list(bucket.list_blobs(versions=True))
                require(
                    all(b.name.startswith(("runtime/", "receipts/", "requests/")) for b in blobs),
                    "儲存區含有本場以外的檔案，已保留",
                )
                for blob in blobs:
                    blob.delete(if_generation_match=blob.generation, timeout=30)
                bucket.delete(timeout=30)
        if self.state["project_bindings"]:
            self.inspect("agent_sa")  # A recreated, differently-owned account must not be touched.
            self.inspect("role")
            policy = self.gcloud(["projects", "get-iam-policy", self.config["project"]])
        for binding in self.state["project_bindings"]:
            for member in self.binding_members(binding, policy):
                self.gcloud(
                    [
                        "projects",
                        "remove-iam-policy-binding",
                        self.config["project"],
                        f"--member={member}",
                        f"--role={binding['role']}",
                        "--condition=None",
                    ]
                )
        for kind in ("role", "agent_sa", "server_sa"):
            if kind in self.state["planned"] and self.inspect(kind) is not None:
                if kind == "role":
                    self.gcloud(["iam", "roles", "delete", self.state["role_id"]])
                else:
                    self.gcloud(["iam", "service-accounts", "delete", self.state[kind]])
        self.verify_cleanup()
        self.state["cleaned"] = True
        self.save()

    def verify_cleanup(self):
        if self.state is None:
            print("No state to verify.")
            return
        remaining = []
        for kind in self.state["planned"]:
            if kind in {"server_sa", "agent_sa"}:
                if not self.account_absent(kind, after_delete=True):
                    remaining.append(kind)
            elif self.inspect(kind) is not None:
                remaining.append(kind)
        if self.find_runtime() is not None:
            remaining.append("runtime")
        if self.state["project_bindings"]:
            policy = self.gcloud(["projects", "get-iam-policy", self.config["project"]])
            if any(self.binding_members(binding, policy) for binding in self.state["project_bindings"]):
                remaining.append("project_iam_binding")
        if remaining:
            raise Blocked(f"Cleanup incomplete: {remaining}")
        print(
            "Tracked billable resources are absent. Shared APIs and retained Cloud Logging entries remain; IAM soft-deletion metadata may remain."
        )

    def deploy_runtime(self, update=False):
        from lab.agent import TaipeiAgent

        state = self.state
        existing = self.find_runtime()
        if existing and not update:
            print("Agent Runtime 已部署。")
            return
        if update:
            require(existing, "找不到原本的 Runtime")
        elif state.get("runtime_requested"):
            raise Blocked("已送出建立要求，請用 status 查驗，不重送。")
        for key in ("agent_sa", "bucket", "template", "service"):
            require(self.inspect(key), f"找不到 {key}")
        require(self.inspect("service")["status"]["url"] + "/mcp" == state["endpoint"], "MCP 端點不符")
        agent = TaipeiAgent(self.config["project"], state["endpoint"], state["template"], state["bucket"])
        runtime = self.runtimes()
        with tempfile.TemporaryDirectory(dir=".state") as directory:
            subprocess.run(["uv", "build", "--wheel", "--out-dir", directory], check=True)
            (built,) = Path(directory).glob("*.whl")
            wheel = Path(built.name)
            require(not wheel.exists(), "請先檢查是否有前次中斷的 wheel")
            shutil.copy2(built, wheel)
            try:
                deps = [
                    line.strip()
                    for line in Path("requirements-runtime.txt").read_text().splitlines()
                    if line.strip() and not line.lstrip().startswith("#")
                ]
                logger = logging.getLogger("agentplatform_genai.runtimes")
                logger.setLevel(logging.INFO)
                logger.addHandler(logging.StreamHandler())
                deploy = runtime.update if update else runtime.create
                target = {"name": existing.api_resource.name} if update else {}
                state["runtime_requested"] = True
                self.save()
                remote = deploy(
                    **target,
                    agent=agent,
                    config={
                        "display_name": state["prefix"],
                        "staging_bucket": "gs://" + state["bucket"],
                        "gcs_dir_name": "runtime",
                        "requirements": deps + [wheel.name],
                        "extra_packages": [wheel.name],
                        "python_version": "3.12",
                        "service_account": state["agent_sa"],
                        "labels": self.labels,
                        "min_instances": 0,
                        "max_instances": 1,
                        "container_concurrency": 1,
                        "resource_limits": {"cpu": "1", "memory": "1Gi"},
                        "env_vars": {"OTEL_SDK_DISABLED": "true"},
                        "agent_framework": "langgraph",
                    },
                )
                state["runtime"] = remote.api_resource.name
                self.save()
                print("Agent Runtime 已部署", state["runtime"])
            finally:
                wheel.unlink(missing_ok=True)
