# Инженерный аудит проекта AutoHarness: архитектура, качество кода, мертвые функции, нейрослоп и готовность к продакшну

**Дата аудита и актуализации:** 2026-12-05  
**Объект аудита:** репозиторий `D:/Projects/autoharness` (ветка `main`, базовый коммит `763827c` + исправления по результатам аудита, пакетная версия `1.2.0`)  
**Методология:** статический анализ кодовой базы (`src/autoharness/`: 70 Python-модулей с учетом выделенных в ходе рефакторинга `agent_tools.py`, `code_references.py`, `memory_store.py`, `state_primitives.py`), граф зависимостей `autoharness codemap --arch`, `ruff`, `mypy`, `vulture` и полный прогон `pytest -q -n auto` (`1476 passed, 3 skipped`).

---

## 1. Резюме, зрелость проекта и готовность к Production (Executive Summary)

У проекта ярко выраженная **«двухслойная геология»** — он состоит из двух разных инженерных слоев под одной крышей:

1. **Слой 1 — Фундаментальное ядро v0.1–v1.0:** продуманный, зрелый инструмент дисциплины для ИИ-агентов (`init` → `search` → `brief` → `vet/trust` → `verify run` → `critic` → `teardown`), плюс рабочий MCP Gateway и перехватчики хуков (`PreToolUse`/`Stop`). Здесь честная модель угроз ([docs/security.md](file:///D:/Projects/autoharness/docs/security.md#L1-L100)), подпись записей задач через HMAC (`task.sig`) вне репозитория, защита от пересказа вердикта критика через одноразовый `ANSWER-ID`, фильтрация переменных окружения (`PASS_ENV`) и запрет HTTP-редиректов в MCP-клиенте ([mcp_client.py](file:///D:/Projects/autoharness/src/autoharness/mcp_client.py#L23-L45)).
2. **Слой 2 — Настройка v1.1–v1.4 (периферийные ИИ-подсистемы):** ряд модулей с громкими академическими названиями (*«Harness²»*, *«Propose–Probe–Compose»*, *«LEANN Vector Index»*, *«Perplexity-Style Peer Challenge»*). В ходе текущего цикла исправлений критические баги и симулякры в этом слое были обезврежены (переведены в честный `fail-closed` режим и очищены от захардкоженных баллов), однако часть неподключенных к CLI «тестовых островов» и архитектурных циклов все еще требует плановой зачистки.

### Сводная матрица оценки (Production Scorecard — после исправлений)

| Измерение | Оценка | Статус | Краткое обоснование |
| :--- | :---: | :---: | :--- |
| **Ядро дисциплины агента (`init`/`brief`/`critic`/`teardown`)** | **8.5 / 10** | 🟢 Production-ready | Удерживает агентов от хаотичного кодинга «из памяти», надежные локи и HMAC-целостность |
| **Интеграция хуков и MCP Gateway** | **8.0 / 10** | 🟢 Рабочее | Поддержка 11 агентов, рабочий stdio/HTTP прокси; `Gateway._call` декомпозирован в `_HANDLERS` с `_safe_project_path`, `sandbox.py` использует `node --permission` |
| **Продвинутые ИИ-подсистемы (`probe`, `drive`, `slots`, `vector`, `peer_challenge`)** | **6.0 / 10** | 🟡 Обезврежено (fail-closed) | Заглушки и бутафория удалены (`drive` не закрывает баги вхолостую, `probe` не выдумывает баллы, `slots` не содержит `strict_powershell`), но часть фич не подключена к CLI |
| **Архитектурная чистота и связность модулей** | **6.5 / 10** | 🟡 Улучшено | Убраны 10 `import *` в `cli.py`, выделены 4 общих модуля (`state_primitives.py`, `memory_store.py`, `agent_tools.py`, `code_references.py`), но в `codemap --arch` сохраняется `5` циклических компонент (`316` ребер) |
| **Тестовое покрытие и CI-гейты** | **8.0 / 10** | 🟢 Рабочее | Полный прогон `pytest -q -n auto` (`1476 passed, 3 skipped`), в CI добавлены `ruff`, `vulture` и `mypy` (пока покрывает 9 из 70 модулей) |
| **Релизная и репозиторная гигиена** | **7.0 / 10** | 🟡 Улучшено | Удалены `dashboard.html` и `.gemini/skills/*`, `ai_market_comparison.md` перенесен в `docs/design/`, навык `python-architecture` переписан под проект; `dist/` добавлен в `.gitignore` |
| **ИТОГОВАЯ ЗРЕЛОСТЬ ПРОЕКТА** | **7.3 / 10** | **Production-capable Beta** | **Ядро и границы безопасности надежны; оставшийся долг — зачистка ~7 неподключенных функций и расширение `mypy` на остальные модули** |

---

## 2. Архитектура, состояние и конкурентность

### 2.1. Профиль кодовой базы и зависимости
- **Зависимости рантайма ([pyproject.toml](file:///D:/Projects/autoharness/pyproject.toml#L10-L11)):** `0` (`dependencies = []`, чистая стандартная библиотека Python; `tree-sitter` вынесен в опциональный extra `codemap`).
- **Декомпозиция CLI:** в [cli.py](file:///D:/Projects/autoharness/src/autoharness/cli.py#L17-L55) устранены 10 wildcard-импортов (`from ... import *`), команды импортируются явно.
- **Типизация и статанализ ([pyproject.toml](file:///D:/Projects/autoharness/pyproject.toml#L68-L99)):** в CI ([tests.yml](file:///D:/Projects/autoharness/.github/workflows/tests.yml#L24-L36)) добавлены `pytest -q -n auto`, `ruff check src`, `vulture` (`min_confidence = 100`) и `mypy` (на текущем этапе охватывает 9 модулей: `codemap.py`, `cli.py`, `state_primitives.py`, `memory_store.py`, `agent_tools.py`, `code_references.py`, `sandbox.py`, `probe.py`, `slots.py`).

### 2.2. Хранение состояния и конкурентность
- **Разделенное состояние:** пользовательские сессии, ключи подписи, рецепты и глобальные навыки хранятся в `~/.autoharness/` (`state_primitives.home()`), а артефакты задач, бэклог, память и снапшоты — в `<project>/.autoharness/`.
- **Файловые блокировки:**
  - Основная кросс-процессная блокировка реализована в [transactions.locked](file:///D:/Projects/autoharness/src/autoharness/transactions.py#L45-L86) поверх `writer.lock` (`msvcrt.locking` / `fcntl.flock`) с защитой от реентерабельности через `threading.local`.
  - В [swarm.py](file:///D:/Projects/autoharness/src/autoharness/swarm.py#L214-L251) используется отдельная блокировка `swarm_persistence_lock` без thread-local реентерабельного флага.
  - В [sentinel.py](file:///D:/Projects/autoharness/src/autoharness/sentinel.py#L143-L176) создание снапшота синхронизировано с `transactions.locked`, использует UUID в ID (`snap-{ts_id}-{uuid}`) и потоковое хеширование `hashlib.file_digest` с ограничением размера `10_000_000` байт.
- **SQLite-хранилища:** обе базы ([memory_store.py](file:///D:/Projects/autoharness/src/autoharness/memory_store.py#L43-L55) и [drive.CheckpointStore](file:///D:/Projects/autoharness/src/autoharness/drive.py#L424-L437)) настроены с `timeout=30.0`, `PRAGMA busy_timeout = 5000` и `PRAGMA journal_mode = WAL` для безопасной конкурентной работы.

### 2.3. Граф зависимостей и циклические связи (`codemap --arch`)
- Функция [build_dependency_graph](file:///D:/Projects/autoharness/src/autoharness/codemap.py#L958-L1020) индексирует в том числе отложенные импорты внутри функций (`dependency_imports`) и корректно разрешает корневой пакет как при запуске на `src`, так и напрямую на `src/autoharness`: на текущем дереве граф содержит `70` модулей, `316` внутренних ребер и `5` циклических компонент.
- Наиболее перегруженные по сложности узлы остаются в [hooks.py](file:///D:/Projects/autoharness/src/autoharness/hooks.py#L890-L1125) (`cmd_hook`) и [evidence.py](file:///D:/Projects/autoharness/src/autoharness/evidence.py#L1239-L1530) (`critic_prompt`). Диспетчер [Gateway._call](file:///D:/Projects/autoharness/src/autoharness/gateway.py#L813-L863) уже разгружен в таблицу `_HANDLERS`.

---

## 3. Выполняет ли проект свою задачу?

Главная цель AutoHarness — **принудительно провести ИИ-агента через инженерный цикл: подготовка и поиск источников → формализованный бриф → проверка доверия инструментов → проверяемые тесты → независимый критик → сохранение опыта**.

### Что работает надежно:
1. **Принудительный гейтинг через хуки ([hooks.py](file:///D:/Projects/autoharness/src/autoharness/hooks.py#L890-L1125)):** блокирует редактирование файлов до `init` и `brief`, ограничивает циклы повторов (`REPEAT_LIMIT = 5`) и правки без ревью (`EDITS_BEFORE_CRITIC = 20`), корректно стартует на Windows через `sys.executable -m autoharness hook`.
2. **Контракт брифа и защита от «пустых проверок» ([commands/briefing.py](file:///D:/Projects/autoharness/src/autoharness/commands/briefing.py#L20-L144), [runs.py](file:///D:/Projects/autoharness/src/autoharness/runs.py#L1-L120)):** проверяет реальность поисковых запросов, привязку `verify run` к `tree_state` и отсекает примитивные проверки (`hollow_check`).
3. **Независимый критик и целостность ([evidence.py](file:///D:/Projects/autoharness/src/autoharness/evidence.py#L765-L851), [answers.py](file:///D:/Projects/autoharness/src/autoharness/answers.py#L1-L90)):** подпись `task.sig` и одноразовый `ANSWER-ID` не дают агенту подменить ответ критика своим пересказом.
4. **Скоринг доверия и статический сканер навыков ([trust.py](file:///D:/Projects/autoharness/src/autoharness/trust.py#L1-L120)):** проверяет пространства имен реестра MCP, сканирует скачиваемые навыки во временной папке и изолирует секреты через `${ENV_VAR}`.

---

## 4. Исправленные слабые места и остающиеся риски

### Что было критически сломано и уже исправлено:
1. **Ложное закрытие задач в `drive.py` и `swarm.py`:** ранее `default_backlog_executor` создавал пустые задачи без `command`, `default_task_executor` возвращал `success=True`, а `run_drive_loop` закрывал реальные баги через `followups.close(...)`. Сейчас оба исполнителя падают с ошибкой (`fail-closed`), а `run_drive_loop` дополнительно требует реального изменения дерева (`compute_tree_state`) и наличия `test_command` ([drive.py](file:///D:/Projects/autoharness/src/autoharness/drive.py#L219-L315), [swarm.py](file:///D:/Projects/autoharness/src/autoharness/swarm.py#L1225-L1232)).
2. **Разрушительный `git clean -fd` в `drive.py`:** заменен на откат к захваченному снапшоту через `sentinel.rollback_to_snapshot` ([drive.py](file:///D:/Projects/autoharness/src/autoharness/drive.py#L209-L216)).
3. **Path Traversal в `gateway.py` и скрытый `shell=True` в `cmd_skim`:** добавлена централизованная проверка `_safe_project_path` ([gateway.py](file:///D:/Projects/autoharness/src/autoharness/gateway.py#L805-L856)); [cmd_skim](file:///D:/Projects/autoharness/src/autoharness/commands/subsystems.py#L501-L522) требует явный `--cmd` (`execute_command`) и положительный `timeout`.
4. **Изоляция Code Mode в `sandbox.py`:** добавлен запуск Node с `--permission` и зачистка `NODE_OPTIONS`/`NODE_PATH`/`LD_PRELOAD` ([sandbox.py](file:///D:/Projects/autoharness/src/autoharness/sandbox.py#L232-L242)).
5. **Бесконечные ожидания `subprocess.run` и неатомарная запись хуков:** добавлен `timeout` в [consequence.py](file:///D:/Projects/autoharness/src/autoharness/consequence.py#L180-L186) и [evidence.py](file:///D:/Projects/autoharness/src/autoharness/evidence.py#L400-L408), а [install_agy_hook](file:///D:/Projects/autoharness/src/autoharness/hooks.py#L1309-L1327) переведен на `transactions.atomic_write`.

### Что все еще остается в долгу:
1. **`mypy` покрывает только 9 из 70 модулей ([pyproject.toml](file:///D:/Projects/autoharness/pyproject.toml#L77-L89)):** остальные модули ядра (`hooks.py`, `evidence.py`, `gateway.py`, `drive.py`, `sentinel.py`, `swarm.py`) все еще проверяются через `follow_imports = "skip"`.
2. **Оставшиеся циклические зависимости:** в графе `codemap --arch` сохраняются 5 циклических кластеров, в том числе связка `cli.py` ↔ `hooks.py` ↔ `commands/*` и `evidence.py` ↔ `runs.py` ↔ `sentinel.py`.
3. **Устаревшие разделы и неактивные функции в коде («тестовые острова»):** ряд функций, описанных в `README.md`, все еще не подключены к CLI/Gateway и вызываются только из unit-тестов.

---

## 5. Неподключенные функции («тестовые острова») и мертвый код

Статический сканер `vulture` (`min_confidence = 100`) после зачистки `is_openspec_installed`, `SandboxError` и `compute_ast_blast_radius` проходит с нулем замечаний (`exit 0`). Однако часть функциональных блоков в `src/autoharness/` по-прежнему **не имеет точек входа в CLI или Gateway** и существует только в паре со своими unit-тестами:

| Подсистема | Неподключенные функции | Координаты в `src/` | Статус |
| :--- | :--- | :--- | :--- |
| **Layered Review Folding** | `fold_reviews`, `format_folded_context` | [context_pruning.py](file:///D:/Projects/autoharness/src/autoharness/context_pruning.py#L37-L98) | Не вызываются в продукте (присутствуют только в `tests/`) |
| **Multiagent Peer Challenge** | `extract_critic_claims`, `create_peer_challenge`, `synthesize_peer_resolution`, `format_peer_challenge_report` | [reviewers.py](file:///D:/Projects/autoharness/src/autoharness/reviewers.py#L113-L193) | Бутафорский арбитраж убран (`unresolved`), но к `cmd_review` / `cmd_critic` функции не подключены |
| **Sentinel TDD Red/Green** | `record_tdd_red_phase`, `verify_tdd_green_phase`, `get_tdd_status` | [sentinel.py](file:///D:/Projects/autoharness/src/autoharness/sentinel.py#L555-L755) | Не подключены к `cmd_sentinel` или `gateway.py` |
| **Machine-Native DOM Perception** | `HTMLPerceptionParser`, `extract_dom_perception`, `verify_runtime_perception`, `format_perception_report` | [stencil.py](file:///D:/Projects/autoharness/src/autoharness/stencil.py#L809-L1070) | Не подключены к `cmd_stencil` |
| **Swarm Boundary Contracts** | `validate_boundary_contracts` | [swarm.py](file:///D:/Projects/autoharness/src/autoharness/swarm.py#L1099-L1153) | Не вызывается из `execute_swarm_plan` или `swarm verify` |
| **Skill ROI Recommendations** | `skill_roi_recommendations` | [lessons.py](file:///D:/Projects/autoharness/src/autoharness/lessons.py#L291-L351) | Не выводится в `init` или `teardown` |
| **State-Bound Receipt Verifier** | `verify_state_bound_receipt` | [evidence.py](file:///D:/Projects/autoharness/src/autoharness/evidence.py#L1592-L1605) | Запись дайджеста работает, но проверка нигде не вызывается |

---

## 6. Нейрослоп (AI Slop): что обезврежено и что осталось

1. **Обезвреженные симулякры:**
   - [probe.py](file:///D:/Projects/autoharness/src/autoharness/probe.py#L115-L146): убраны фейковые траектории с захардкоженными баллами; без реального `runner_fn` возвращает пустой список и `winner_score: None`.
   - [slots.py](file:///D:/Projects/autoharness/src/autoharness/slots.py#L71-L108): удалены захардкоженные личные правила автора (`strict_powershell: True`, `no_bash_syntax: True`), слоты честно помечены `read_only: True`.
   - [vector.py](file:///D:/Projects/autoharness/src/autoharness/vector.py#L1-L7): документация и контракт приведены к реальности (честный feature hashing n-грамм вместо маркетингового «LEANN semantic index»).
   - [reviewers.py](file:///D:/Projects/autoharness/src/autoharness/reviewers.py#L159-L177): удалено наивное опровержение критика по совпадению двух слов.
2. **Очищенные следы копипасты:**
   - Переписан [.agents/skills/python-architecture/SKILL.md](file:///D:/Projects/autoharness/.agents/skills/python-architecture/SKILL.md#L1-L20) (ранее содержал ссылки на чужой проект `APM CLI` и `src/apm_cli/`).
   - Удалены корневые артефакты `dashboard.html` и `.gemini/skills/*`, а `ai_market_comparison.md` перенесен в [docs/design/ai_market_comparison.md](file:///D:/Projects/autoharness/docs/design/ai_market_comparison.md#L1-L30).
3. **Что еще остается из дублирования:**
   - Параллельное хранение снапшотов в `sentinel.py` (метаданные + `rewind_id`) поверх `transactions.snapshot_files` и отдельная блокировка `swarm_persistence_lock` в `swarm.py` вместо единой `transactions.locked`.
   - Два параллельных AST-сканера безопасности (`trust._python_findings` и `vet.AstSecurityVisitor`).
   - В `git tag -l` присутствуют только теги `v1.0.0` и `v1.2.0`, а версия пакета в [pyproject.toml](file:///D:/Projects/autoharness/pyproject.toml#L7) и [`__init__.py`](file:///D:/Projects/autoharness/src/autoharness/__init__.py#L3) остается `1.2.0` (метки `v1.3.0`/`v1.4.0` встречаются только в сообщениях коммитов).

---

## 7. Чего не хватает для полноценного Production

1. **Реального раннера в `drive` и `swarm` (или явного удаления этих команд из публичного API):** сейчас `drive` и `swarm` безопасно отказывают без `task_executor`/`command`, но не имеют встроенного адаптера вызова CLI-агентов (в отличие от `reviewers.py`, который уже умеет запускать `claude`, `codex`, `agy`, `kimi`).
2. **Расширения `mypy` на все 70 модулей** и устранения оставшихся 5 циклических компонент в `codemap --arch`.
3. **Решения по 7 «тестовым островам»:** либо подключить их к CLI (`sentinel tdd`, `stencil perception`, `review challenge`), либо удалить, чтобы `README.md` и кодовая база совпадали на 100%.
