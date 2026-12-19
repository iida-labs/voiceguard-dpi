"""Load an agent from its agents/<name>.yaml config file."""
import os
from pathlib import Path

import yaml

from voiceguard.agents import Agent
from voiceguard.agents.openai_compatible import OpenAICompatibleAgent


def load_agent(path: str | Path) -> Agent:
    config = yaml.safe_load(Path(path).read_text())
    adapter = config["adapter"]
    if adapter != "openai_compatible":
        raise ValueError(f"{path}: unknown adapter {adapter!r} (known: openai_compatible)")

    # system_prompt is a path relative to the current directory (the repo root).
    system_prompt = Path(config["system_prompt"]).read_text() if config.get("system_prompt") else None
    api_key = None
    if config.get("api_key_env"):
        api_key = os.environ.get(config["api_key_env"])
        if api_key is None:
            raise ValueError(f"{path}: environment variable {config['api_key_env']} is not set")

    return OpenAICompatibleAgent(
        model=config["model"],
        endpoint=config["endpoint"],
        params=config.get("params") or {},
        system_prompt=system_prompt,
        api_key=api_key,
    )
