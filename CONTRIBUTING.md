# Contributing to kproc

Thank you for your interest in contributing to **kproc**! Every contribution—bug fixes, new features, platform testing, benchmarks, documentation improvements, or example scripts—is warmly welcomed.

## Ways to Contribute
- **Code & Native Engine**: Improvements to src/kproc.krn (KiranaLang native engine) or the Python ctypes wrapper in python/src/kproc/.
- **Tests & Edge Cases**: Reproducible test cases for interactive CLIs, Windows/Linux/macOS timeout behavior, syncio, or ANSI stripping.
- **Documentation & Examples**: Clearer API docs, cookbook recipes, or typo fixes.
- **Bug Reports**: Open a structured issue with OS, Python version, and a minimal reproducer.

## Local Development Setup

`powershell
# 1. Build the native KiranaLang engine (optional if only editing Python wrapper)
./scripts/build_native.ps1

# 2. Install Python package in editable mode and run tests
pip install -e python/
pytest
`

## Pull Request Guidelines
1. Fork the repository and create a focused feature/fix branch.
2. Keep changes clean, readable, and well-tested.
3. Open a Pull Request describing the motivation, changes, and test verification.

---
**Author:** Ravikirana Byadarahalli · **Sponsor:** [RV Anveshana](https://rvanveshana.com)