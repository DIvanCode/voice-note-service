# voice-note-service

Telegram-бот для подготовки структурированных заметок агента по недвижимости из голосовых сообщений.

Серверная конфигурация распознаёт речь через GigaAM-v4 RNNT `raw` и извлекает поля заметки через Qwen3-8B Q4_K_M в `llama.cpp`. Подтверждённые заметки отправляются в CRM через HTTP-клиент, а встроенная CRM сохраняет агентов, клиентов и заметки в PostgreSQL.

## Стек

- Python 3.12
- aiogram 3.x
- GigaAM-v4 RNNT `raw` в Docker, OpenAI Whisper для альтернативного запуска
- llama.cpp с локальной GGUF-моделью
- long polling
- aiogram `MemoryStorage` — данные текущей заметки живут только в памяти процесса

## Системная зависимость

Распознавание использует `ffmpeg` для чтения Telegram OGG/Opus. Он должен быть установлен в системе и доступен в `PATH`.

Ubuntu / Debian:

```bash
sudo apt update
sudo apt install ffmpeg
```

## Локальный запуск без Docker

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env

export TELEGRAM_BOT_TOKEN="..."
export WHISPER_MODEL="small"

python -m bot.main
```

Перед обработкой голосовых сообщений без Docker установите `llama.cpp` и подготовьте GGUF-модель согласно `extractor/config/model.json`, затем запустите сервер через `python extractor/app/main.py`. При первом запуске Whisper скачает свои веса. Для локальной проверки на слабой машине можно временно выбрать меньшую модель через `WHISPER_MODEL`.

## Быстрый запуск на Ubuntu

Установите [Docker Engine и Compose plugin](https://docs.docker.com/engine/install/ubuntu/), затем из каталога проекта выполните:

```bash
./scripts/ubuntu-deploy.sh
```

Скрипт создаст `.env`, запросит токен Telegram и скачает GGUF-модель. Перед запуском CRM настройте три секретных параметра по [инструкции CRM](docs/crm.md). Для NVIDIA GPU используйте `./scripts/ubuntu-deploy.sh --gpu`.

Для тестов:

```bash
pip install -e '.[dev]'
pytest
```

## Что уже работает

- `/start` с короткой инструкцией пользователю;
- получение Telegram voice;
- подсказка о пересылке второго voice после завершения/отмены текущей заметки;
- скачивание аудио в bytes;
- локальное распознавание через GigaAM или Whisper;
- отдельная FIFO-очередь для каждой модели, по одной активной задаче на этап;
- нормализация телефонных номеров из распознанного текста перед сохранением в CRM;
- безопасный временный `.ogg` файл с гарантированным удалением;
- извлечение шести полей заметки через локальную модель;
- preview;
- редактирование лида, темы, описания, следующего шага, срока и дополнительной информации;
- запрет отправки в CRM без лида и темы; предупреждение о пустых рекомендуемых полях;
- confirm/cancel flow;
- in-memory состояние;
- обработка ошибок без логирования содержимого пользовательских данных;
- unit-тесты orchestration-логики.

## Извлечение полей заметки

`NoteExtractionService` вызывает локальную модель в worker thread и переводит её результат в поля заметки. Лидом служит адрес объекта или номер телефона человека. Если модель не нашла лид или тему, пользователь добавляет их вручную перед отправкой; тестовые значения не подставляются.

«Описание», «Следующий шаг» и «Срок» рекомендуются: бот предупреждает, если они пусты, но не блокирует отправку. «Дополнительная информация» необязательна.

## CRM

Встроенная CRM хранит данные в PostgreSQL. Веб-интерфейс имеет аккаунты администратора и агентов, список клиентов, индивидуальные карточки с неизменяемыми заметками, архив и ручное управление Telegram ID. Бот проверяет доступ через CRM при каждом действии, а формат `POST /public/client/add-note` сохранён.

Подробнее: [запуск и API CRM](docs/crm.md). Старый mock используется только в регрессионных тестах, не в Compose.


## Развёртывание на Ubuntu

Для сервера нужны Git, Docker Engine с Compose plugin, `curl`, доступ к источникам моделей и образов. Установка Docker описана в [официальной инструкции для Ubuntu](https://docs.docker.com/engine/install/ubuntu/). Запускайте команды от пользователя с доступом к Docker; скрипт не устанавливает системные пакеты и не требует `sudo`.

```bash
git clone https://github.com/DIvanCode/voice-note-service.git
cd voice-note-service
./scripts/ubuntu-deploy.sh
```

При первом запуске скрипт создаёт `.env` с правами `600`, скрыто запрашивает `TELEGRAM_BOT_TOKEN`, скачивает [Qwen3-8B-Q4_K_M.gguf](https://huggingface.co/Qwen/Qwen3-8B-GGUF/blob/main/Qwen3-8B-Q4_K_M.gguf) в `extractor/models/` и проверяет контрольную сумму файла. Образ бота загружает GigaAM и готовит ONNX-веса при сборке. Повторный запуск использует кэш сборки и имеющийся файл Qwen.

Пилотный профиль рассчитан на Linux с 8 vCPU, 16 ГиБ RAM и 50 ГБ SSD. По умолчанию каждому этапу отведено по четыре потока. Распознавание следующей записи может идти параллельно с извлечением полей из предыдущей. Очереди находятся в памяти процесса.

Compose использует готовый [официальный образ `llama.cpp`](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md), поэтому клонировать и собирать `llama.cpp` на сервере больше не требуется. Файл Qwen хранится отдельно от образа, а расшифровки обрабатываются в памяти. Бот работает через Telegram long polling: открывать входящий порт не нужно. Сервис бота стартует после проверки готовности модели и CRM.

### Другая модель или NVIDIA GPU

Для Whisper укажите `STT_BACKEND=whisper` и `WHISPER_MODEL` в `.env`. Существующие `.env` сохраняются. При переходе со старой конфигурации проверьте `MODEL_FILE`, `STT_BACKEND` и параметры `LLAMA_*` по `.env.example`.

Чтобы использовать свой GGUF-файл, скопируйте его в `extractor/models/`, укажите имя файла в `.env` через `MODEL_FILE` и повторно запустите скрипт. Существующий файл скрипт не скачивает заново.

Для NVIDIA GPU сначала установите драйвер и [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). Затем выполните:

```bash
./scripts/ubuntu-deploy.sh --gpu
```

Этот режим использует готовый образ `server-cuda` и параметр `LLAMA_GPU_LAYERS` из `.env`. Если нужна другая версия CUDA или специальная сборка, можно указать свой образ через `LLAMA_CUDA_IMAGE` в `.env`. CPU-образ аналогично переопределяется через `LLAMA_IMAGE`.

### Проверка и управление

```bash
docker compose ps
docker compose logs -f bot crm llama
docker compose restart
docker compose down
```

Для GPU-режима добавляйте к командам `docker compose` параметры `-f compose.yaml -f compose.cuda.yaml`. Чтобы обновить код и перезапустить сервисы, выполните `git pull` и снова `./scripts/ubuntu-deploy.sh` (или с `--gpu`). Скрипт сохранит существующий `.env` и модель.

Для работы с настоящей CRM задайте HTTPS URL и API-ключ, см. `docs/crm.md`.

## Обновление с прежнего образа (кэш Whisper)

Если `whisper_cache` раньше был создан под root, до первого запуска новой версии выполните однократную миграцию прав:

```bash
docker compose stop bot
docker compose --profile maintenance run --rm --no-deps whisper-cache-migrate
docker compose up -d --build bot
```

Миграция запускается отдельным сервисом без сети и секретов. При новом развёртывании она не требуется.
