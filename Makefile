SHELL := /bin/bash
PY := .venv/bin/python
PIP := .venv/bin/python -m pip

.PHONY: help install install-mac install-server model llama run demo doctor test lint format clean speed

help:
	@echo "make install-mac   # 创建 venv + 安装接入层依赖"
	@echo "make model         # 下载默认 GGUF（Qwen3-8B Q8_0，约 8.1GiB）"
	@echo "make llama         # 前台运行 llama-server（外部托管模式）"
	@echo "make run           # 启动机器人（默认自动拉起 llama-server）"
	@echo "make demo          # 离线演示（无需 QQ/模型）"
	@echo "make doctor        # 环境/预算自检"
	@echo "make speed         # 测 prompt/生成 tok/s"
	@echo "make test          # 运行测试"

.venv:
	python3 -m venv .venv
	$(PIP) install -U pip setuptools wheel

install: .venv
	$(PIP) install -e '.[server]'

install-mac: install

install-server: install

model: .venv
	HF_HOME=$$PWD/.hf-cache HF_HUB_DISABLE_XET=1 $(PY) -m serein_ai download-model

llama: .venv
	bash scripts/serve_llama.sh

run: .venv
	@echo "启动中… 每次生成后会输出：速度 | prompt ... | 输出 ... tok/s"
	$(PY) -m serein_ai run

demo: .venv
	$(PY) -m serein_ai demo

doctor: .venv
	$(PY) -m serein_ai doctor

speed: .venv
	$(PY) -m serein_ai speed

test: .venv
	$(PY) -m pytest

lint: .venv
	$(PY) -m ruff check src tests
	$(PY) -m ruff format --check src tests

format: .venv
	$(PY) -m ruff check src tests --fix
	$(PY) -m ruff format src tests

clean:
	rm -rf .pytest_cache .ruff_cache src/*.egg-info
