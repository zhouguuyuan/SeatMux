# Required Rust extension

SeatMux uses PyO3 for historical tool argument validation. Every history check enters Rust. Where serde cannot represent the input, the extension uses the CPython JSON rules to distinguish invalid input from supported integers, nesting and surrogates. It never rewrites the original arguments. The main package builds `_seatmux_history_kernel` with [setuptools-rust](https://github.com/PyO3/setuptools-rust) (MIT) and the locked Cargo dependencies. There is no separate extension package. A matching wheel needs no Rust toolchain at runtime.

For source builds, install stable Rust, Cargo and a C linker. Run the normal installation from the repository root (see [Quick start](../README.md#quick-start)). Rebuild after changing Rust code. In the installed environment, verify loading with:

```sh
python -c 'from _seatmux_history_kernel import validate_object'
python -m pytest -q tests/test_history_kernel.py
```

The test requires the project’s development dependencies. If the extension is missing or incompatible, reinstall the entire package for the active interpreter and platform. To roll back, restore the previous application wheel and its dependencies together; do not remove the extension from a running installation.
