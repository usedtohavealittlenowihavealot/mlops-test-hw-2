# ДЗ2 · запуск, проверка и сдача

Архив содержит полный исходный проект. Для публикации перенеси его файлы в уже клонированный репозиторий ДЗ1.

## 1. Обновить репозиторий ДЗ1

Распакуй ZIP рядом с папкой репозитория. В примере существующий репозиторий называется `mnist-hw1`.

```bash
unzip mnist-hw2.zip
rsync -a mnist-hw2/ mnist-hw1/
cd mnist-hw1
git status --short
git add .
git commit -m "Deploy MNIST inference to Kubernetes"
git push origin main
```

Во вкладке **Actions** дождись успешных сборок AMD64 и ARM64. Затем выпусти два релиза. Версия приложения задаётся тегом при сборке образа.

```bash
git tag v2.0.0
git tag v2.0.1
git push origin v2.0.0 v2.0.1
```

Дождись зелёных запусков **Build and publish** по обоим тегам. GHCR-пакет, использованный в ДЗ1, уже публичный. Теги и digest ДЗ1 сохраняются.

## 2. Получить digest двух релизов

Выполняй из корня репозитория.

```bash
IMAGE_A=$(python3 tools/ghcr_refs.py v2.0.0) &&
IMAGE_B=$(python3 tools/ghcr_refs.py v2.0.1) &&
printf '%s\n%s\n' "$IMAGE_A" "$IMAGE_B"
```

Ожидаются две разные ссылки с `@sha256:`. Ссылки также видны в сводке соответствующих запусков Actions.

## 3. Поднять Kubernetes на Mac M1

Запусти Docker Desktop. Если `kubectl` и Minikube ещё не установлены:

```bash
brew install kubectl minikube
```

Запусти отдельный профиль и включи Metrics Server для бонуса HPA.

```bash
minikube start -p mnist-hw2 --driver=docker --cpus=4 --memory=6144
minikube -p mnist-hw2 addons enable metrics-server
kubectl --context mnist-hw2 get nodes
kubectl --context mnist-hw2 get storageclass
kubectl --context mnist-hw2 wait apiservice/v1beta1.metrics.k8s.io \
  --for=condition=Available --timeout=180s
```

Для PVC используется стандартный динамический StorageClass. В другом кластере можно передать `--storage-class ИМЯ` в команду `demo`.

## 4. Прогнать все критерии

Выполни в том же терминале, в котором заданы `IMAGE_A` и `IMAGE_B`.

```bash
python3 tools/hw2.py --context mnist-hw2 --namespace mnist-hw2 demo --full \
  --image "$IMAGE_A" --next-image "$IMAGE_B" --report results/hw2.json
```

Сценарий создаёт namespace и Secret, применяет манифесты и выполняет проверки.

| Строка отчёта | Что подтверждает |
| --- | --- |
| `PASS deployment_service_probes` | Две Ready-реплики, digest, ресурсы, пробы и запрос по DNS ClusterIP |
| `PASS configmap_restart` | После изменения `MODEL_NAME` и перезапуска обе реплики принимают новое имя. Затем восстанавливается исходное имя |
| `PASS pvc_recovery` | Job Completed, том Bound, одинаковый SHA-256 и read-only у обеих реплик, восстановление после удаления Pod |
| `PASS port_forward` | Внешний запрос через port-forward вернул цифру `7` |
| `PASS rollout_rollback` | Две реплики переходят на новую версию и возвращаются на первый digest |
| `PASS database_features` | Тот же HTTP-запрос даёт `3 → 7` после SQL UPDATE. Исходная запись восстанавливается |
| `PASS hpa` | Под нагрузкой число Ready-реплик растёт `2 → 3` и возвращается к `2` |

Нагрузочный Job отправляет запросы около 105 секунд. Затем проверка ждёт уменьшения масштаба. При сбое после установки отчёт сохраняет пройденные пункты и сообщение об ошибке. Состояние кластера можно проверить командами:

```bash
kubectl --context mnist-hw2 -n mnist-hw2 get deploy,pods,svc,pvc,job,hpa
kubectl --context mnist-hw2 -n mnist-hw2 logs job/model-download
kubectl --context mnist-hw2 -n mnist-hw2 describe hpa inference
kubectl --context mnist-hw2 -n mnist-hw2 get events --sort-by=.metadata.creationTimestamp
```

Базовый сценарий доступен без публикации ДЗ2 и без Metrics Server. Он использует публичный релиз ДЗ1.

```bash
python3 tools/hw2.py --context mnist-hw2 --namespace mnist-hw2-base demo \
  --report results/hw2-base.json
```

## 5. Получить ссылку на кластерный прогон в CI

В **Actions → HW2 Kubernetes → Run workflow** введи полные ссылки из `IMAGE_A` и `IMAGE_B`. Workflow поднимет отдельный kind-кластер, установит Metrics Server и выполнит ту же проверку. Скачай артефакт **hw2-kubernetes** с отчётом после успешного запуска.

## 6. Что сдать

- Ссылку на репозиторий с манифестами в `k8s/` и примерами в `examples/`.
- Два полных URI образов с digest, HTTP и порт 8080. Основной запрос `POST /v2/models/mnist-12/infer`.
- `results/hw2.json` из успешного полного прогона и ссылку на зелёный workflow **HW2 Kubernetes**, если запускался в CI.
- При необходимости приложить сгенерированные манифесты. Команда `demo` создаёт Secret с временными паролями. В манифест для сдачи пароли не попадают.

```bash
mkdir -p results
python3 tools/hw2.py render --full --image "$IMAGE_A" > results/kubernetes.yaml
```
