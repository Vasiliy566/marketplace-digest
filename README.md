# Marketplace Morning Digest Assistant

Асинхронный AI-ассистент для менеджера магазина товаров для дома на маркетплейсе: каждое утро анализирует выгрузку продаж/рекламы/остатков, находит проблемные SKU и отправляет в Telegram короткую сводку с конкретными действиями.

Собран по **Clean Architecture** (4 слоя, зависимости строго внутрь), на **PostgreSQL (`asyncpg`)**, **Langfuse** (Prompt Management + Observability) и **Python 3.12** (`ruff`, `mypy --strict`, `pytest`, multi-stage Docker, GitHub Actions CI с живым PostgreSQL).

![Архитектура пайплайна](docs/architecture.png)

---

## 1. Почему такая архитектура (главные решения)

### Гибрид «детерминированные правила + LLM с guardrail»
- **Почему не «скормить сырую CSV в LLM»:** языковые модели ошибаются в арифметике (ДРР, дни до обнуления остатка, % просадки), нестабильно держат пороги и тратят лишние токены на здоровые товары.
- **Как сделано:**
  1. Слой `domain/analyzer.py` за `O(N)` в точной десятичной арифметике (`Decimal`) считает все метрики, фильтрует здоровые SKU и отдаёт только факты по проблемным товарам (0 токенов).
  2. LLM (`infrastructure/llm_openai.py`) получает готовый JSON фактов и возвращает структурированный `DigestDraft` (Pydantic v2) — её задача только сжать и понятно сформулировать сводку для менеджера.
  3. **Верификация точности AI (`domain/guardrails.py`):** `validate_draft_grounding()` сверяет точное множество SKU в ответе LLM с детерминированным анализом. Если модель придумала лишний SKU, продублировала или потеряла проблемный — срабатывает `GuardrailViolationError` и автоматический fallback на `build_deterministic_draft()`. Менеджер в любом случае получает точную сводку без галлюцинаций.

### Clean Architecture (порты и адаптеры)
Зависимости направлены строго внутрь — домен и use cases не знают ни про PostgreSQL, ни про HTTP, ни про Telegram:

```text
src/marketplace_digest/
├── domain/           # Чистый домен: Pydantic-модели, Decimal-анализатор, guardrails, ошибки
├── application/      # Порты (typing.Protocol) и Use Cases (TaskGroup + Semaphore + timeout)
├── infrastructure/   # Адаптеры: PostgreSQL (asyncpg), Langfuse, OpenAI-API, Telegram, CSV, Settings
└── presentation/     # CLI + Composition Root (DI-сборка зависимостей)
```

- Замена CSV на API Ozon/Wildberries = один новый адаптер под `SalesLoaderPort` без единой правки в `domain/` и `application/`.
- В `--dry-run` и юнит-тестах вместо PostgreSQL/Telegram подключаются `InMemoryDigestStore` и `ConsoleNotifier` через те же `Protocol`.

### PostgreSQL (`asyncpg`) и идемпотентность
- Вместо SQLite используется асинхронный пул `asyncpg.Pool` с таблицей `digest_runs` и ограничением `UNIQUE(store_name, report_date, payload_hash)`.
- Повторный запуск крона или рестарт контейнера на той же выгрузке не отправит дубль менеджеру.
- Индекс `(store_name, report_date DESC)` готов к истории по десяткам магазинов.

### Langfuse (Prompt Management + Observability) с безопасным fallback
- Промпты хранятся и версионируются в репозитории (`prompts/system.md`, `prompts/user.md`) и могут управляться без деплоя через **Langfuse UI** (`marketplace-digest-system`, `marketplace-digest-user`, label `production`).
- `LangfusePromptProvider` асинхронно забирает актуальную версию из Langfuse REST API v2; если Langfuse не задан или недоступен — автоматически откатывается на локальные `prompts/*.md`.
- `LangfuseTraceRecorder` отправляет неблокирующие трейсы (режим `llm`/`deterministic`, версия промпта, число проблемных SKU, итоговый HTML) в `/api/public/ingestion`.

### Что сознательно отбросил
- **Тяжёлые агентные фреймворки (LangChain / CrewAI):** для линейного утреннего пайплайна добавляют лишнюю магию, скрытые промпты и хрупкие зависимости. Прямой `httpx.AsyncClient` + Pydantic v2 прозрачнее, быстрее и тестируется без сети.
- **Очереди (Kafka/RabbitMQ) на старте:** для 10–100 магазинов хватает `asyncio.TaskGroup` + `asyncio.Semaphore(MAX_CONCURRENCY)` + `asyncio.timeout`. Когда магазинов станет тысячи — воркеры выносятся поверх того же `RunStoreDigestUseCase`.

---

## 2. Правила детекции аномалий (`domain/analyzer.py`)

| Правило | Порог (настраивается в `.env`) | Уровень | Действие для менеджера |
|---|---|---|---|
| Слив рекламы | `ad_spend > 0` и `orders == 0` | 🔴 HIGH | Срочно поставить рекламу на паузу и проверить карточку |
| Высокий ДРР | `ДРР > 15%` (`>= 22.5%` → HIGH) | 🟡 / 🔴 | Снизить ставки / отключить неэффективные ключи, проверить конверсию |
| Низкий остаток | `< 7 дней` по средним заказам (`<= 3 дн.` → HIGH) | 🟡 / 🔴 | Запланировать допоставку сегодня, притормозить рекламу |
| Просадка выручки | `<= -25%` день-к-дню (`<= -40%` → HIGH) | 🟡 / 🔴 | Проверить позиции в выдаче, цены конкурентов и свежие отзывы |

На тестовом датасете (`data/marketplace_sales.csv`: 14 SKU товаров для дома × 3 дня) ассистент выделяет ровно **7 проблемных SKU** (4 срочных, 3 внимания) и скрывает **7 здоровых**, чтобы не зашумлять сводку.

---

## 3. Быстрый старт (2–5 минут)

### Вариант A: Мгновенный dry-run без внешних сервисов
```bash
uv sync
uv run marketplace-digest --input data/marketplace_sales.csv --dry-run
```

### Вариант B: Полный стек (PostgreSQL + Langfuse UI + запуск дайджеста)
```bash
# 1. Поднять PostgreSQL (порт 5439) и Langfuse UI (http://localhost:3030)
docker compose up -d postgres langfuse

# 2. Загрузить prompts/system.md и prompts/user.md в Langfuse UI
uv run python scripts/seed_langfuse.py

# 3. Запустить дайджест против реального PostgreSQL + Langfuse
POSTGRES_DSN=postgresql://digest:digest_dev_password@localhost:5439/marketplace_digest \
LANGFUSE_HOST=http://localhost:3030 \
LANGFUSE_PUBLIC_KEY=pk-lf-demo-public \
LANGFUSE_SECRET_KEY=sk-lf-demo-secret \
uv run marketplace-digest --input data/marketplace_sales.csv --dry-run
```
Вход в локальный Langfuse UI (`http://localhost:3030`): `demo@deepsync.local` / `DemoPassword123!`.

### Вариант C: Docker-контейнер одной командой
```bash
docker build -t marketplace-digest:latest .
docker run --rm marketplace-digest:latest --input data/marketplace_sales.csv --dry-run
```

### Проверки качества
```bash
make check   # ruff format + ruff check + mypy --strict + pytest --cov
```

---

## 4. 5 вопросов менеджеру перед запуском в продакшн

1. **Маржинальность по категориям:** порог ДРР 15% единый на весь магазин или для высокомаржинальных позиций (текстиль/декор) допустимо 20–25%, а для низкомаржинальной посуды — не выше 10%?
2. **Плечо допоставки:** сколько дней реально едет поставка на склад маркетплейса (FBO/FBS) — 3 дня, 7 или 14? От этого зависит порог `LOW_STOCK_DAYS_THRESHOLD`.
3. **Сезонность и акции:** сравниваем выручку строго день-к-дню или к тому же дню прошлой недели (чтобы понедельник после выходных не давал ложных тревог)?
4. **Порог шума по обороту:** стоит ли скрывать из срочных алертов мелкие SKU с расходом < 300 ₽/день, чтобы менеджер сначала чинил товары с максимальным влиянием на прибыль?
5. **Точка отправки и расписание:** во сколько по МСК приходит утренняя сводка (например, 09:00), нужен ли отдельный чат для срочных алертов и ссылка прямо на карточку товара в кабинете WB/Ozon?
