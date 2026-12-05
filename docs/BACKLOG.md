# AutoHarness Engineering Backlog & Architectural Roadmap

> **Ключевой инвариант AutoHarness:** Zero Runtime Dependencies (только чистая стандартная библиотека Python 3.11+).  
> **Текущая версия:** `v1.4.0` (все ключевые инициативы дайджестов 04.11–05.12.2026 внедрены).

---

## 📋 Открытые задачи (Backlog)

| Инициатива | Компонент | Приоритет | Статус | Первоисточник / Вдохновение |
|---|---|---|---|---|
| **15 / 29. Provider Rate-Limit Failover & Tiered Routing** | `src/autoharness/gateway.py`, `circuit.py` | P2 (Опционально) | ⏸️ Отложено | [Codo](https://github.com/DomaAI/Codo), [vieforge](https://github.com/vieforge/vieforge) |
| **14b. Полный Event-Sourcing лог для Swarm DAG** | `src/autoharness/swarm.py` | P3 (Опционально) | ⏸️ Отложено | [kiso](https://github.com/vincemakes/kiso) |

---

## ✅ Внедрено (v1.2.0 – v1.4.0)

### v1.4.0 (Дайджест 05.12.2026)
- **#17. Skills over MCP (ленивая загрузка) & Elicitation** (`src/autoharness/gateway.py`: `harness_skills_list`, `harness_skill_load`, `harness_elicit`) — ✅ Внедрено
- **#24. Durable Checkpointing State Machine на SQLite + 16×9 сетка** (`src/autoharness/drive.py`, `stencil.py`) — ✅ Внедрено
- **#25. Кодовый граф Blast-Radius + Boundary Contracts** (`src/autoharness/consequence.py`, `swarm.py`) — ✅ Внедрено
- **#26. Сигнатуры детекции агентских атак (ThreatDefence)** (`src/autoharness/consequence.py`) — ✅ Внедрено
- **#27. Пошаговый транзакционный `file rewind` без Git** (`src/autoharness/transactions.py`, `cli.py`) — ✅ Внедрено
- **#28. Телеметрия эффективности навыков (Skill ROI + outcomes)** (`src/autoharness/telemetry.py`, `lessons.py`) — ✅ Внедрено

### v1.2.0 – v1.3.0 (Дайджесты 04.11–28.11.2026)
- **#1–#8, #10.** Git Worktree, Intent Lease & SwarmReceipt, AST-гейткипер `vet.py`, Circuit Breaker `circuit.py`, Runtime Perception `stencil.py`, Peer Review `reviewers.py`, Телеметрия `telemetry.py`, TDD-харнесс `sentinel.py`, Маскирование секретов `secrets.py` — ✅ Внедрено (#9 мобильный комплаенс — ❌ Исключено).
- **#11–#13, #16, #18–#23.** Post-Verification DRA `evidence.py`, Git Worktree Hygiene `swarm.py`, Shell/DB анализ `consequence.py`, Сжатие/Pruner `compression.py` / `context_pruning.py`, Hindsight Replay `lessons.py`, Skill Enforcement `sentinel.py`, State-bound квитанции `evidence.py`, Visual Critic `stencil.py`, Runtime Policy Enforcement `sentinel.py`, QA-конвейер `swarm.py` / `reviewers.py` — ✅ Внедрено.
