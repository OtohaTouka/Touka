# ruff: noqa: E402, T201
"""Smoke Test for Memory Tool Integration (ResourceManager, Vault, Memory).

The task list lives in ToukaProxy's mission_tools (ADR-0343); smoke_mission_awareness.py covers it.

Verifies the real connectivity between ToukaProxy and ToukaMemory in Integrated Mode.
"""

import asyncio
import io
import re
import sys
from pathlib import Path
from unittest.mock import patch

from lib.sandbox_env import enable_smoke_sandbox, run_cleanup_steps

enable_smoke_sandbox("memory_tools")

# 1. 設置路徑 (SSOT)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROXY_DIR = PROJECT_ROOT / "ToukaProxy"
# 注意：ToukaMemory 的 src 目錄需要被加入 sys.path
MEMORY_SRC_DIR = PROJECT_ROOT / "ToukaMemory" / "src"

if str(PROXY_DIR) not in sys.path:
    sys.path.insert(0, str(PROXY_DIR))
if str(MEMORY_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(MEMORY_SRC_DIR))

# 匯入核心組件
# 整合模式下的工具載入
from memory_server.factual import FactualStore
from memory_server.tools import memory_tool_registry
from memory_server.vector import VectorStore
from src.models.identity import AgentIdentity
from src.services.resource_manager import resource_manager


class _EmbeddingVector(list[float]):
    def tolist(self) -> list[float]:
        return list(self)


class _DeterministicSentenceTransformer:
    """Local embedding fake; never resolves or downloads a Hugging Face model."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    def get_sentence_embedding_dimension(self) -> int:
        return 8

    def encode(self, text: str) -> _EmbeddingVector:
        seed = sum((index + 1) * ord(char) for index, char in enumerate(text))
        return _EmbeddingVector(float((seed + offset * 17) % 97 + 1) for offset in range(8))


def _new_id(reply: object) -> str:
    """The first ID in a reply is the part that was just saved."""
    found = re.search(r"\(ID: (fact_\w+)\)", str(reply))
    if found is None:
        print(f"[!] No note ID in the reply: {reply}")
        sys.exit(1)
    return found.group(1)


def _expect(
    step: str, reply: object, *, has: tuple[str, ...] = (), lacks: tuple[str, ...] = ()
) -> None:
    """Stop with the whole reply when words are missing, or are there and should not be."""
    wrong = [word for word in has if word not in str(reply)] + [
        word for word in lacks if word in str(reply)
    ]
    if wrong:
        print(f"[!] {step}: {wrong} in {reply}")
        sys.exit(1)
    print(f"[OK] {step}")


@patch(
    "memory_server.vector.SentenceTransformer",
    new=_DeterministicSentenceTransformer,
)
async def run_memory_smoke_test():
    print("[*] Starting Memory & Tool Integration Smoke Test")

    # 使用 DebugAgent 進行測試 (Identity SSOT)
    identity = AgentIdentity.for_role(agent_id="DebugAgent", role="Debugger", capabilities=["*"])

    print(f"[*] Identity: {identity.agent_id} (Role: {identity.display_role})")

    # --- 1. ResourceManager 測試 ---
    print("\n[1] Testing ResourceManager...")
    personal_vault = resource_manager.agent_drive(identity)  # 個人空間是區內路徑（ADR-0293）
    if personal_vault is None:
        print("[!] Failed to resolve personal vault path.")
        sys.exit(1)
    print(f"[OK] Resolved Personal Vault: {personal_vault.display()}")

    # --- 2. VaultTools 測試 ---
    print("\n[2] Testing Integrated VaultTools...")
    vault_tool = memory_tool_registry.get("vault_tools")
    if not vault_tool:
        print("[!] VaultTools not found in registry.")
        sys.exit(1)

    # 建立測試檔案 (使用 vault_tool 以符合 SSOT 法規)
    await vault_tool(
        vault="personal",
        action="write",
        path="smoke_test.txt",
        content="Hello from Smoke Test",
        identity=identity,
    )

    # 執行 list
    result = await vault_tool(vault="personal", action="list", identity=identity)
    print(f"[OK] Vault List Result: {result}")
    if "smoke_test.txt" not in str(result):
        print("[!] smoke_test.txt not found in list.")
        sys.exit(1)

    # --- 3. MemoryManager 測試 ---
    print("\n[3] Testing Integrated MemoryManager (Vector DB)...")
    memory_tool = memory_tool_registry.get("memory_tools")
    if not memory_tool:
        print("[!] memory_tools not found in registry.")
        sys.exit(1)

    async def find() -> str:
        return await memory_tool(action="query", query="optimized date", identity=identity)

    # 記一件事、改、忘掉、放回（ADR-0401）
    before = "Touka system was optimized on 2026-05-03."
    after = "Touka system was optimized again on 2026-06-18."
    old_id = _new_id(await memory_tool(action="save", content=before, identity=identity))
    _expect("Saved note is found", await find(), has=(before, old_id))

    changed = await memory_tool(
        action="update", kind="changed", fact_id=old_id, content=after, identity=identity
    )
    new_id = _new_id(changed)
    _expect("Both wordings come back together", await find(), has=(before, after))

    await memory_tool(action="forget", fact_id_to_archive=new_id, identity=identity)
    _expect("Put-away note keeps its words to itself", await find(), lacks=(before, after))

    await memory_tool(action="update", kind="bring_back", fact_id=new_id, identity=identity)
    _expect("Note is back word for word", await find(), has=(before, after))

    print("\n" + "=" * 50)
    print("[SUCCESS] All Memory Integration Tests Passed!")
    print("=" * 50)


if __name__ == "__main__":
    # 強制使用 UTF-8 輸出 (Windows 環境)
    if sys.platform == "win32":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

    try:
        asyncio.run(run_memory_smoke_test())
    finally:
        run_cleanup_steps(
            VectorStore.close_all_clients,
            FactualStore.close_all_connections,
        )
