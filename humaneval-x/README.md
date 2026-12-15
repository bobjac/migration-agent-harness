# HumanEval-X

Completed Java-to-Python function-level benchmark (notebooks 02–15; notebook 01 is retained in the MigrationBench archive). Historical milestone: `c0b824680362ce8afa9269485c65aa864ce0c31f`.

- [Notebooks](notebooks/)
- [Golden, smoke and security manifests](benchmarks/)
- [Foundation setup](FOUNDATION_SETUP.md)
- [Research and findings](research-and-findings.md)
- [Regression tests](tests/)

Existing generated artifacts retain their original paths so historical report replay remains possible. The shared Python package remains at `../src/migration_agent_harness/` for import compatibility; see the [ownership audit](../docs/repository-organization.md) before reusing its function-specific modules.
