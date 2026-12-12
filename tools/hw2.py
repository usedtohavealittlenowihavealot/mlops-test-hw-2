#!/usr/bin/env python3
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from port_forward import verify as verify_port_forward

ROOT = Path(__file__).resolve().parents[1]
BASE_IMAGE = (
    "ghcr.io/usedtohavealittlenowihavealot/mlops-test-hw-1@"
    "sha256:35244a8ed08e6d51205bf69b19a1df6c519f7a636ae61f1dcdcbd8ec1405cdc8"
)
CLIENT = "hw2-client"
INFERENCE = "app.kubernetes.io/name=inference"
MODEL = "mnist-12"
CHECKSUM = (ROOT / "models/SHA256SUMS").read_text().split()[0]
DIGIT = (ROOT / "examples/digit-7.json").read_text()
FEATURE = (ROOT / "examples/feature-demo.json").read_text()
HTTP_CODE = """
import json, sys, urllib.error, urllib.request
url, method = sys.argv[1:]
body = sys.stdin.buffer.read() if method == 'POST' else None
req = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'})
try:
    response = urllib.request.urlopen(req, timeout=10)
except urllib.error.HTTPError as exc:
    response = exc
with response:
    print(json.dumps([response.status, json.load(response)]))
"""


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest_ref(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]+@sha256:[0-9a-f]{64}", value):
        raise argparse.ArgumentTypeError("Ожидается IMAGE@sha256:<64 hex>")
    return value


def label(value):
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value):
        raise argparse.ArgumentTypeError("Недопустимое имя ресурса Kubernetes")
    return value


def namespace(value):
    if label(value) in {"default", "kube-system", "kube-public", "kube-node-lease"}:
        raise argparse.ArgumentTypeError("Укажи отдельный namespace для ДЗ2")
    return value


class Cluster:
    def __init__(self, options):
        self.namespace = options.namespace
        self.context = options.context

    def invoke(self, *args, data=None, check=True, namespaced=True):
        cmd = ["kubectl"]
        if self.context:
            cmd += ["--context", self.context]
        if namespaced:
            cmd += ["--namespace", self.namespace]
        result = subprocess.run([*cmd, *args], input=data, capture_output=True, text=True, timeout=310)
        if check and result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip())
        return result

    def get(self, *args):
        return json.loads(self.invoke("get", *args, "-o", "json").stdout)

    def apply(self, manifest, *, create=False):
        data = manifest if isinstance(manifest, str) else json.dumps(manifest)
        self.invoke("create" if create else "apply", "-f", "-", data=data)

    def run_in(self, pod, *args, data=None):
        stdin = ["-i"] if data is not None else []
        return self.invoke("exec", *stdin, pod, "--", *args, data=data).stdout.strip()

    def request(self, pod, url, payload=None, status=200):
        answer = self.run_in(pod, "python", "-c", HTTP_CODE, url, "GET" if payload is None else "POST",
                             data=payload)
        actual, body = json.loads(answer)
        require(actual == status, f"{url}: HTTP {actual}, ожидался {status}. {body}")
        return body

    def rollout(self, name):
        self.invoke("rollout", "status", f"deployment/{name}", "--timeout=260s")

    def wait(self, resource, condition, timeout=250):
        self.invoke("wait", f"--for=condition={condition}", resource, f"--timeout={timeout}s")

    def service_url(self):
        return f"http://inference.{self.namespace}.svc:8080"


def render(cluster, args):
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "k8s"
        shutil.copytree(ROOT / "k8s", target)
        config = target / "base/kustomization.yaml"
        image, digest = args.image.split("@", 1)
        contents = re.sub(r"(?m)^    newName: .+$", f"    newName: {image}", config.read_text())
        contents = re.sub(r"(?m)^    digest: .+$", f"    digest: {digest}", contents)
        config.write_text(contents)
        if args.storage_class:
            pvc = target / "base/pvc.yaml"
            pvc.write_text(pvc.read_text().replace("spec:\n", f"spec:\n  storageClassName: {args.storage_class}\n", 1))
        return cluster.invoke("kustomize", str(target / ("full" if args.full else "base")),
                              namespaced=False).stdout


def ensure_secret(cluster):
    exists = cluster.invoke("get", "secret", "inference-db", "--ignore-not-found", "-o", "name")
    if exists.stdout.strip():
        return
    cluster.apply({
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": "inference-db"},
        "stringData": {
            "username": "mnist_reader",
            "password": secrets.token_urlsafe(24),
            "admin-password": secrets.token_urlsafe(24),
        },
    }, create=True)


def deploy(cluster, args):
    found = cluster.invoke("get", "namespace", args.namespace, "--ignore-not-found", "-o", "name", namespaced=False)
    if not found.stdout.strip():
        cluster.invoke("create", "namespace", args.namespace, namespaced=False)
    if args.full:
        ensure_secret(cluster)
    cluster.apply(render(cluster, args))
    cluster.wait("job/model-download", "complete")
    if args.full:
        cluster.rollout("inference-db")
    cluster.rollout("inference")
    print(f"Ready: inference in {args.namespace}", flush=True)


def pod_spec(command, *, mount=None):
    container = {
        "name": "client", "image": BASE_IMAGE, "command": command,
        "resources": {"requests": {"cpu": "100m", "memory": "32Mi"},
                      "limits": {"cpu": "1", "memory": "128Mi"}},
        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                            "capabilities": {"drop": ["ALL"]}},
    }
    spec = {
        "restartPolicy": "Never", "automountServiceAccountToken": False,
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001,
                            "seccompProfile": {"type": "RuntimeDefault"}},
        "containers": [container],
    }
    if mount is not None:
        container["volumeMounts"] = [{"name": "request", "mountPath": "/request", "readOnly": True}]
        spec["volumes"] = [{"name": "request", "configMap": {"name": mount}}]
    return spec


@contextmanager
def client(cluster):
    name = f"{CLIENT}-{secrets.token_hex(3)}"
    cluster.apply({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name},
                   "spec": pod_spec(["python", "-c", "import time; time.sleep(1500)"])}, create=True)
    try:
        cluster.wait(f"pod/{name}", "Ready", 90)
        yield name
    finally:
        cluster.invoke("delete", "pod", name, "--wait=false", "--ignore-not-found", check=False)


def deployment(cluster):
    return cluster.get("deployment", "inference")


def ready_pods(cluster):
    items = cluster.get("pods", "-l", INFERENCE)["items"]
    return [pod for pod in items if not pod["metadata"].get("deletionTimestamp")
            and any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", []))]


def wait_replicas(cluster, count, timeout=210):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pods = ready_pods(cluster)
        if len(pods) == count and deployment(cluster)["spec"].get("replicas") == count:
            return pods
        time.sleep(3)
    raise RuntimeError(f"Не дождались {count} Ready-реплик inference")


def class_id(response):
    return next(output["data"][0] for output in response["outputs"] if output["name"] == "class_id")


def check_replica(cluster, pod, model=MODEL):
    name = pod["metadata"]["name"]
    base = "http://127.0.0.1:8080"
    require(cluster.request(name, f"{base}/v2/models/{model}")["name"] == model, "Некорректное имя модели")
    require(class_id(cluster.request(name, f"{base}/v2/models/{model}/infer", DIGIT)) == 7, "Неверный класс")
    result = cluster.run_in(name, "python", "-c",
        "import hashlib,json,os; from pathlib import Path; p=Path(os.environ['MODEL_PATH']); "
        "print(json.dumps([str(p), hashlib.sha256(p.read_bytes()).hexdigest(), "
        "bool(os.statvfs(p).f_flag & os.ST_RDONLY)]))"
    )
    path, checksum, read_only = json.loads(result)
    require(path == "/models/mnist-12.onnx" and checksum == CHECKSUM and read_only,
            f"{name}: неверный файл или том смонтирован с правом записи")
    return name


def verify_base(cluster, probe, record):
    cluster.rollout("inference")
    pods = wait_replicas(cluster, 2)
    pod_specification = deployment(cluster)["spec"]["template"]["spec"]
    container = pod_specification["containers"][0]
    require("@sha256:" in container["image"], "Образ Deployment должен быть зафиксирован по digest")
    require(all(container["resources"][key].get(resource) for key in ("requests", "limits")
                for resource in ("cpu", "memory")), "Отсутствуют requests/limits")
    require(container["readinessProbe"]["httpGet"]["path"] == "/v2/health/ready"
            and container["livenessProbe"]["httpGet"]["path"] == "/v2/health/live", "Неверные пробы")
    require(cluster.get("service", "inference")["spec"]["type"] == "ClusterIP", "Неверный тип Service")
    url = cluster.service_url()
    require(class_id(cluster.request(probe, f"{url}/v2/models/{MODEL}/infer", DIGIT)) == 7, "Ошибка Service")
    record("deployment_service_probes", {"pods": [check_replica(cluster, pod) for pod in pods],
                                        "server": cluster.request(probe, url + "/v2"),
                                        "image": container["image"]})

    config = cluster.get("configmap", "inference-config")["data"]
    require(config.get("MODEL_NAME") == MODEL, "Для проверки нужен исходный MODEL_NAME")
    renamed = MODEL + "-check"
    try:
        patch_model_name(cluster, renamed)
        cluster.rollout("inference")
        for pod in wait_replicas(cluster, 2):
            check_replica(cluster, pod, renamed)
        cluster.request(probe, f"{url}/v2/models/{MODEL}", status=404)
    finally:
        patch_model_name(cluster, MODEL)
        cluster.rollout("inference")
    record("configmap_restart", {"name_before": MODEL, "name_tested": renamed, "restored": MODEL})

    job = cluster.get("job", "model-download")
    pvc = cluster.get("pvc", "inference-data")
    require(job["status"].get("succeeded") == 1 and pvc["status"]["phase"] == "Bound",
            "Job должен завершиться, PVC должен быть Bound")
    original = wait_replicas(cluster, 2)[0]["metadata"]
    cluster.invoke("delete", "pod", original["name"], "--wait=true", "--timeout=90s")
    restored = wait_replicas(cluster, 2)
    require(all(p["metadata"]["uid"] != original["uid"] for p in restored), "Pod не заменён")
    require(cluster.get("job", "model-download")["metadata"]["uid"] == job["metadata"]["uid"]
            and cluster.get("pvc", "inference-data")["metadata"]["uid"] == pvc["metadata"]["uid"],
            "Job или PVC пересозданы")
    record("pvc_recovery", {"removed": original["name"], "ready_pods": [check_replica(cluster, p) for p in restored],
                            "claim": "inference-data", "sha256": CHECKSUM,
                            "download_log": cluster.invoke("logs", "job/model-download").stdout.strip()})


def patch_model_name(cluster, name):
    patch = json.dumps({"data": {"MODEL_NAME": name}})
    cluster.invoke("patch", "configmap", "inference-config", "--type=merge", "-p", patch)
    cluster.invoke("rollout", "restart", "deployment/inference")


def verify_rollout(cluster, probe, args, record):
    original = deployment(cluster)
    image = original["spec"]["template"]["spec"]["containers"][0]["image"]
    version = cluster.request(probe, cluster.service_url() + "/v2")["version"]
    require(image != args.next_image, "Для обновления нужны два разных digest")
    require(version != args.next_version, "У нового образа должна отличаться версия в /v2")
    revision = original["metadata"]["annotations"]["deployment.kubernetes.io/revision"]

    def versions(expected):
        pods = wait_replicas(cluster, 2)
        values = [cluster.request(pod["metadata"]["name"], "http://127.0.0.1:8080/v2")["version"] for pod in pods]
        require(values == [expected] * 2, f"Неожиданные версии Pod: {values}")
        require(class_id(cluster.request(probe, f"{cluster.service_url()}/v2/models/{MODEL}/infer", DIGIT)) == 7,
                "После обновления inference не вернул 7")
        return values

    try:
        cluster.invoke("set", "image", "deployment/inference", f"inference={args.next_image}")
        cluster.rollout("inference")
        upgraded = versions(args.next_version)
    finally:
        cluster.invoke("rollout", "undo", "deployment/inference", f"--to-revision={revision}")
        cluster.rollout("inference")
    require(deployment(cluster)["spec"]["template"]["spec"]["containers"][0]["image"] == image,
            "Откат не восстановил digest")
    record("rollout_rollback", {"original": version, "upgraded": upgraded, "rolled_back": versions(version),
                                "first_image": image, "second_image": args.next_image})


def db_update(cluster, digit):
    sql = ("UPDATE public.digit_features SET pixels = sources.pixels "
           "FROM public.digit_features AS sources "
           f"WHERE digit_features.feature_id = 'demo' AND sources.feature_id = 'digit-{digit}';")
    output = cluster.run_in("deployment/inference-db", "sh", "-ec",
        'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" '
        '-v ON_ERROR_STOP=1 -c "$1"', "psql", sql
    )
    require(output == "UPDATE 1", f"Не обновилась запись demo: {output}")


def verify_features(cluster, probe, record):
    cluster.rollout("inference-db")
    url = f"{cluster.service_url()}/v2/models/{MODEL}/infer"
    local = f"http://127.0.0.1:8080/v2/models/{MODEL}/infer"
    pods = [pod["metadata"]["name"] for pod in wait_replicas(cluster, 2)]

    def prediction(expected):
        actual = class_id(cluster.request(probe, url, FEATURE))
        copies = [class_id(cluster.request(pod, local, FEATURE)) for pod in pods]
        require(actual == expected and copies == [expected] * len(pods),
                f"Ожидался класс {expected}, Service={actual}, Pod={copies}")
        return actual

    try:
        db_update(cluster, 3)
        before = prediction(3)
        db_update(cluster, 7)
        after = prediction(7)
        missing = json.loads(FEATURE)
        missing["parameters"]["feature_id"] = "unknown"
        cluster.request(probe, url, json.dumps(missing), status=404)
        require(class_id(cluster.request(probe, url, DIGIT)) == 7, "Обычный запрос перестал работать")
    finally:
        db_update(cluster, 3)
    record("database_features", {"request": "examples/feature-demo.json", "feature_id": "demo",
                                  "before": before, "after": after, "pods": pods, "restored": 3})


def verify_hpa(cluster, record):
    hpa = cluster.get("hpa", "inference")
    require(hpa["spec"]["minReplicas"] == 2 and hpa["spec"]["maxReplicas"] == 3,
            "HPA должен иметь диапазон 2–3")
    cluster.invoke("get", "--raw", f"/apis/metrics.k8s.io/v1beta1/namespaces/{cluster.namespace}/pods")
    wait_replicas(cluster, 2)
    name = "hw2-load-" + secrets.token_hex(3)
    route = f"{cluster.service_url()}/v2/models/{MODEL}/infer"
    command = ["python", "/request/hpa-load.py", route]
    config = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name},
              "data": {"digit.json": DIGIT, "hpa-load.py": (ROOT / "tools/hpa-load.py").read_text()}}
    spec = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name},
            "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 240,
                     "template": {"spec": pod_spec(command, mount=name)}}}
    cluster.apply(config, create=True)
    ready, metrics, load_summary = [], [], ""
    try:
        cluster.apply(spec, create=True)
        ready = [p["metadata"]["name"] for p in wait_replicas(cluster, 3, timeout=150)]
        metrics = cluster.get("hpa", "inference")["status"].get("currentMetrics", [])
        cluster.wait("job/" + name, "Complete", 255)
        load_summary = cluster.invoke("logs", "job/" + name).stdout.strip()
        require("errors=0" in load_summary, f"Ошибка генератора нагрузки: {load_summary}")
    except Exception:
        logs = cluster.invoke("logs", "job/" + name, "--tail=20", check=False)
        if logs.stdout.strip():
            print(logs.stdout.strip(), file=sys.stderr)
        raise
    finally:
        cluster.invoke("delete", "job", name, "--wait=true", "--timeout=60s", "--ignore-not-found", check=False)
        cluster.invoke("delete", "configmap", name, "--ignore-not-found", check=False)
    restored = wait_replicas(cluster, 2, timeout=210)
    record("hpa", {"replicas": [2, 3, 2], "under_load": ready, "current_metrics": metrics,
                   "without_load": [p["metadata"]["name"] for p in restored], "load_log": load_summary})


def verify(cluster, args):
    data = {"namespace": cluster.namespace, "context": cluster.context,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(), "checks": {}}

    def record(key, details):
        data["checks"][key] = details
        print(f"PASS {key}", flush=True)

    try:
        with client(cluster) as probe:
            verify_base(cluster, probe, record)
            record("port_forward", verify_port_forward(cluster.context, cluster.namespace))
            if args.full:
                verify_rollout(cluster, probe, args, record)
                verify_features(cluster, probe, record)
                verify_hpa(cluster, record)
    except Exception as error:
        data["error"] = str(error)
        raise
    finally:
        output = Path(args.report)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        print(f"Отчёт {output}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Деплой и проверка ДЗ2 в Kubernetes")
    parser.add_argument("--namespace", type=namespace, default="mnist-hw2")
    parser.add_argument("--context", help="Kubeconfig context")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("render", "deploy", "check", "demo"):
        command = commands.add_parser(name)
        command.add_argument("--full", action="store_true", help="PostgreSQL, HPA и проверка обновления")
        if name in ("render", "deploy", "demo"):
            command.add_argument("--image", type=digest_ref)
            command.add_argument("--storage-class", type=label)
        if name in ("check", "demo"):
            command.add_argument("--next-image", type=digest_ref)
            command.add_argument("--next-version", default="2.0.1")
            command.add_argument("--report", default="results/hw2.json")
    args = parser.parse_args()
    if args.command in ("render", "deploy", "demo"):
        if args.full and not args.image:
            parser.error("--full требует --image с digest релиза ДЗ2")
        args.image = args.image or BASE_IMAGE
    if args.full and args.command in ("check", "demo") and not args.next_image:
        parser.error("--full требует --next-image с digest второго релиза")
    cluster = Cluster(args)
    if args.command == "render":
        print(render(cluster, args), end="")
    elif args.command == "deploy":
        deploy(cluster, args)
    elif args.command == "check":
        verify(cluster, args)
    else:
        deploy(cluster, args)
        verify(cluster, args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None
