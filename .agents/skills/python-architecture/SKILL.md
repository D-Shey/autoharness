---
name: python-architecture
description: Use when changing module boundaries or shared Python logic across AutoHarness subsystems.
---

# AutoHarness Python architecture

Keep domain logic under `src/autoharness/` independently callable from the CLI and gateway.
Inspect existing owners before moving shared decisions: `agents.py` owns agent adapters,
`config.py` owns layered settings, `env.py` owns task state, and `transactions.py` owns
workspace recovery. Extend the existing contract rather than copying its policy into another module.

Keep runtime dependencies in the Python standard library. Optional parsers must report their
absence honestly. CLI and gateway adapters should translate input/output while using the same
subsystem behavior and errors. Configuration inventories describe observed state; they must not
claim enforcement or successful execution without evidence.

Verify the affected public entry points and persistence or rollback boundaries with focused tests.
Run tests against this checkout (`.venv/Scripts/python -m pytest` or set `PYTHONPATH=src`);
an installed package elsewhere is not evidence for the changed source.
