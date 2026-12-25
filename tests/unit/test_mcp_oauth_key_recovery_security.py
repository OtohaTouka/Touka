"""MCP 授權的加密金鑰：以 ``.env`` 為準；換到一半停在哪裡都接得回來（ADR-0206、ADR-0207 修訂）.

K1、K2＝舊、新金鑰；「K2＋[K1]」＝用 K2 寫、K1 還讀得到。「只重開」沿用容器建立時的環境變數，
「重建」照現在的 ``.env``。沒有真的等待：時鐘都是假的。
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from src import config
from src.core.exceptions import ErrorCode, ToukaException
from src.protocols.mcp.oauth import keyring
from src.protocols.mcp.oauth.bootstrap import McpOAuthRuntimeBundle
from src.protocols.mcp.oauth.keyring import (
    OAuthKeyFormatError,
    OAuthKeyRingProvider,
    OAuthKeyUnavailableError,
)
from src.protocols.mcp.oauth.models import OAuthKeyRotationPhase as Phase
from src.protocols.mcp.oauth.rotation import OAuthKeyRotationError
from src.protocols.mcp.oauth.store import OAuthStoreCorruptionError
from src.routers import mcp_oauth, mcp_oauth_workload

from tests.support.mcp_oauth_home import (
    KEYS,
    NO_KEYS,
    TEMPLATE,
    WORKLOAD_KEYS,
    Home,
    connect,
    key_in_hand,
    new_key,
    token_of,
)

KEY, RETIRED, PHASE, EPOCH = KEYS
LOST = "is not the one this database was written with"
PUT_BACK = "put it back in .env"
CHANGED = "has other content in .env"
both_kinds = pytest.mark.parametrize("names", [KEYS, WORKLOAD_KEYS], ids=["user", "workload"])


class Killed(BaseException):
    """程序在這裡被砍：不走 ``except Exception``."""


def provider(home: Home, names=KEYS, *, startup="", source="managed") -> OAuthKeyRingProvider:
    return OAuthKeyRingProvider(
        source=source,
        current_value=startup,
        retiring_json="[]",
        lock_path=home.config_dir / "writer.lock",
        bootstrap_enabled=True,
        persist=config.persist_generated_secret,
        persist_many=config.persist_generated_secrets,
        reload_values=lambda: config.read_persisted_secret_values(names),
        current_name=names[0],
        retiring_name=names[1],
        rotation_phase_name=names[2],
        key_epoch_name=names[3],
    )


def slip(key: str) -> str:
    """代號不變、內容打錯一個字，仍然是一把看得懂的金鑰."""
    return key[:-10] + ("A" if key[-10] != "A" else "B") + key[-9:]


async def connected(root, monkeypatch, name="home"):
    """K1 已經在 ``.env``、容器也用 K1 建立，``human-a`` 連著一個帳號."""
    home = Home(root / name, monkeypatch)
    await home.boot(home.new_container())
    container = home.new_container()
    home.now += 1000
    touka = await home.boot(container)
    await connect(touka, home.now)
    return home, container, touka


async def key_only_in_the_container(root, monkeypatch, text=NO_KEYS):
    home = Home(root, monkeypatch, env_text=text)
    container = home.new_container(**{KEY: new_key("k1")})
    touka = await home.boot(container)
    await connect(touka, home.now)
    return home, container, touka


async def finish(home, touka):
    for _ in range(4):
        home.now += 400
        record = await touka.rotation.maintain(now=home.now)
    return record


async def phase(touka) -> Phase:
    return (await touka.rotation.status()).phase


async def killed_after_the_key_was_saved(monkeypatch, touka, now) -> None:
    real = OAuthKeyRingProvider.prepare_rotation

    async def then_killed(self, **kwargs: Any):
        await real(self, **kwargs)
        raise Killed

    with monkeypatch.context() as patch, pytest.raises(Killed):
        patch.setattr(OAuthKeyRingProvider, "prepare_rotation", then_killed)
        await touka.rotation.start(now=now)


async def stopped_before_the_record_closed(home, touka, error) -> None:
    await touka.rotation.start(now=home.now)
    real = touka.store.complete_key_rotation

    async def fail(**_kwargs: Any):
        raise error

    touka.store.complete_key_rotation = fail
    home.now += 700
    with pytest.raises(type(error)):
        await touka.rotation.maintain(now=home.now)
    touka.store.complete_key_rotation = real
    assert await phase(touka) == Phase.WORKER_CONVERGE
    assert json.loads(home.env(RETIRED)) == []


def warnings_of(caplog) -> str:
    return "\n".join(
        record.getMessage() + str(record.exc_info or "")
        for record in caplog.records
        if record.levelname == "WARNING"
    )


# ── 用哪一把 ──────────────────────────────────────────


@both_kinds
async def test_the_saved_key_wins_over_the_one_the_container_started_with(
    tmp_path, monkeypatch, names
):
    home = Home(tmp_path, monkeypatch)
    home.set_env(**{names[0]: new_key("k2"), names[1]: json.dumps([new_key("k1")])})
    ring = await provider(home, names, startup=new_key("k1")).load()
    assert (ring.current.kid, [key.kid for key in ring.retiring]) == ("k2", ["k1"])


@both_kinds
async def test_a_start_says_which_setting_was_changed(tmp_path, monkeypatch, caplog, names):
    home = Home(tmp_path, monkeypatch)
    good = new_key("k1")
    home.set_env(**{names[0]: slip(good)})
    await provider(home, names, startup=good).load()
    [told] = warnings_of(caplog).splitlines()
    assert CHANGED in told
    assert told.startswith(f"{names[0]}: ")


@both_kinds
async def test_an_empty_start_with_a_saved_key_writes_nothing(tmp_path, monkeypatch, names):
    home = Home(tmp_path, monkeypatch)
    home.set_env(**{names[0]: new_key("k1")})
    before = home.env_text()
    assert (await provider(home, names).load()).current.kid == "k1"
    assert home.env_text() == before


async def test_two_first_starts_agree_on_one_key(tmp_path, monkeypatch):
    home = Home(tmp_path, monkeypatch)
    one, two = await asyncio.gather(provider(home).load(), provider(home).load())
    assert one.current == two.current
    assert home.env() == one.current.serialize()


@pytest.mark.parametrize("others", ["absent", "empty"])
async def test_a_file_with_only_the_key_is_enough(tmp_path, monkeypatch, others):
    text = f"{NO_KEYS}{KEY}={new_key('k2')}\n"
    if others == "empty":
        text += "".join(f"{name}=\n" for name in KEYS[1:])
    keys = provider(Home(tmp_path, monkeypatch, env_text=text), startup=new_key("k1"))
    assert (await keys.load()).current.kid == "k2"
    assert not (await keys.reload()).retiring


async def test_an_external_key_never_comes_from_the_file(tmp_path, monkeypatch):
    home = Home(tmp_path, monkeypatch)
    home.set_env(**{KEY: new_key("k2")})
    ring = await provider(home, startup=new_key("k1"), source="external").load()
    assert ring.current.kid == "k1"


@pytest.mark.parametrize("container_key", ["", "k1"])
@pytest.mark.parametrize(
    "value", ["  # 留空會自動產生", '"   "', "\0\0\0"], ids=["note", "spaces", "zeros"]
)
async def test_a_note_or_blank_line_is_not_a_key(tmp_path, monkeypatch, value, container_key):
    home = Home(tmp_path, monkeypatch, env_text=TEMPLATE.replace(f"{KEY}=\n", f"{KEY}={value}\n"))
    given = new_key(container_key) if container_key else ""
    touka = await home.boot(home.new_container(**{KEY: given}))
    in_hand = key_in_hand(touka)
    assert in_hand == "k1" if container_key else in_hand.startswith("managed-")


async def test_a_key_someone_commented_out_is_never_written_over(tmp_path, monkeypatch):
    """容器還有那把就照用；沒有的話寧可不開，也不產生新的蓋掉它."""
    home = Home(tmp_path, monkeypatch)
    key = new_key("k1")
    home.set_env(**{KEY: "#" + key})
    before = home.env_text()
    assert key_in_hand(await home.boot(home.new_container(**{KEY: key}))) == "k1"
    with pytest.raises(OAuthKeyFormatError):
        await home.boot(home.new_container())
    assert home.env_text() == before


@pytest.mark.parametrize("source", ["managed", "external"])
async def test_a_workload_key_only_in_the_container_still_starts(tmp_path, monkeypatch, source):
    home = Home(tmp_path, monkeypatch, env_text=NO_KEYS)
    container = home.new_container(**{WORKLOAD_KEYS[0]: new_key("k1")})
    touka = await home.boot_workload(container, source=source)
    assert await phase(touka) == Phase.STABLE
    await touka.aclose()


# ── 換完或換到一半，重開之後 ──────────────────────────


async def test_every_sign_in_survives_a_restart_after_a_key_change(tmp_path, monkeypatch):
    home, container, touka = await connected(tmp_path, monkeypatch)
    await touka.rotation.start(now=home.now)
    await connect(touka, home.now, "human-b", "two")
    assert (await finish(home, touka)).phase == Phase.STABLE
    home.now += 1000
    touka = await home.boot(container)  # 環境變數仍是 K1
    assert await token_of(touka, home.now) == "access-one"
    assert await token_of(touka, home.now, "human-b") == "access-two"
    await touka.rotation.start(now=home.now)  # 還能再換一次


@pytest.mark.parametrize("how", ["restart", "new container"])
@pytest.mark.parametrize("stage", ["key saved", "re-encrypting", "draining", "converging"])
async def test_killed_at_any_stage_goes_on(tmp_path, monkeypatch, stage, how):
    home, container, touka = await connected(tmp_path, monkeypatch)
    old = key_in_hand(touka)
    await connect(touka, home.now, "human-b", "two")
    if stage == "key saved":
        await killed_after_the_key_was_saved(monkeypatch, touka, home.now)
        want = Phase.PREPARE
    else:
        await touka.rotation.start(now=home.now)
        if stage == "re-encrypting":
            touka.rotation._batch_size = 1
            want = Phase.DUAL_READ_NEW_WRITE
        elif stage == "draining":
            want = Phase.STATE_DRAIN
        else:
            await touka.store.report_worker_epoch("someone", epoch=1, now=home.now)
            home.now += 650
            want = Phase.WORKER_CONVERGE
        await touka.rotation.maintain(now=home.now)
    assert await phase(touka) == want
    home.now += 10
    touka = await home.boot(container if how == "restart" else home.new_container())
    for _ in range(2):  # 剛開機、收尾之後，兩個人都讀得到
        assert await token_of(touka, home.now) == "access-one"
        assert await token_of(touka, home.now, "human-b") == "access-two"
        done = await finish(home, touka)
    assert done.phase == Phase.STABLE
    assert done.current_kid == key_in_hand(touka) != old


@pytest.mark.parametrize("how", ["same process", "restart", "new container"])
async def test_a_change_goes_on_after_the_old_key_left_the_file(tmp_path, monkeypatch, how):
    home, container, touka = await connected(tmp_path, monkeypatch)
    busy = how == "same process"
    error = aiosqlite.OperationalError("database is locked") if busy else Killed()
    await stopped_before_the_record_closed(home, touka, error)
    home.now += 1000
    if not busy:
        touka = await home.boot(container if how == "restart" else home.new_container())
    assert (await touka.rotation.maintain(now=home.now)).phase == Phase.STABLE
    assert touka.store.key_ids == [home.env().split(":")[1]]  # 舊的那把也從記憶體拿掉
    assert await token_of(touka, home.now) == "access-one"
    await touka.rotation.start(now=home.now)


async def test_a_new_database_takes_phase_and_epoch_from_the_file(tmp_path, monkeypatch):
    home, container, touka = await connected(tmp_path, monkeypatch)
    await touka.rotation.start(now=home.now)
    for part in home.config_dir.glob("mcp_oauth.sqlite3*"):
        part.rename(tmp_path / part.name)
    home.now += 1000
    touka = await home.boot(container)
    assert (await touka.rotation.status()).epoch == 2
    assert (await finish(home, touka)).phase == Phase.STABLE


@pytest.mark.parametrize("how", ["written between two steps", "file not there for one start"])
async def test_a_change_the_database_took_back_is_picked_up_again(
    tmp_path, monkeypatch, caplog, how
):
    """``.env`` 是 K2＋[K1]、資料庫記著沒有在換：接著換完，不叫人改檔."""
    home, container, touka = await connected(tmp_path, monkeypatch)
    old = key_in_hand(touka)
    await killed_after_the_key_was_saved(monkeypatch, touka, home.now)
    if how == "written between two steps":
        assert await touka.store.rollback_key_rotation_prepare(epoch=2)
    else:
        aside = home.env_path.with_name("aside")
        home.env_path.rename(aside)
        home.now += 1000
        await home.boot(container)
        aside.replace(home.env_path)
    assert await phase(touka) == Phase.STABLE
    home.now += 1000
    caplog.clear()
    touka = await home.boot(home.new_container())
    assert LOST not in warnings_of(caplog)
    await connect(touka, home.now, "human-b", "two")
    done = await finish(home, touka)
    assert done.phase == Phase.STABLE
    assert done.current_kid == key_in_hand(touka) != old
    assert await token_of(touka, home.now) == "access-one"
    assert await token_of(touka, home.now, "human-b") == "access-two"


async def test_a_workload_change_is_not_taken_back_while_the_file_is_away(tmp_path, monkeypatch):
    home = Home(tmp_path, monkeypatch)
    await (await home.boot_workload(home.new_container())).aclose()
    container = home.new_container()
    touka = await home.boot_workload(container)
    await killed_after_the_key_was_saved(monkeypatch, touka, home.now)
    await touka.aclose()
    aside = home.env_path.with_name("aside")
    home.env_path.rename(aside)
    with pytest.raises((OAuthKeyRotationError, OAuthKeyUnavailableError)):
        await home.boot_workload(container)
    aside.replace(home.env_path)
    touka = await home.boot_workload(container)
    assert await phase(touka) == Phase.STABLE
    await touka.aclose()


# ── 不該往下走的 ──────────────────────────────────────


async def test_the_old_key_still_in_use_stops_the_last_step(tmp_path, monkeypatch):
    home, container, touka = await connected(tmp_path, monkeypatch)
    old = key_in_hand(touka)
    await stopped_before_the_record_closed(home, touka, aiosqlite.OperationalError("busy"))
    await home.db("UPDATE oauth_slots SET slot_kid = ?", (old,))
    home.now += 1000
    with pytest.raises(OAuthStoreCorruptionError):
        await touka.rotation.maintain(now=home.now)
    with pytest.raises(OAuthStoreCorruptionError):  # 缺的那把真的沒有了：開機照樣拒絕
        await home.boot(container)
    assert await phase(touka) == Phase.WORKER_CONVERGE


@pytest.mark.parametrize(
    ("line", "value", "error"),
    [(KEY, "", OAuthKeyUnavailableError), (RETIRED, "[]", OAuthKeyRotationError)],
    ids=["new key gone", "old key gone"],
)
async def test_a_key_missing_from_the_file_stops_the_change(
    tmp_path, monkeypatch, line, value, error
):
    """這時環境變數仍是 K1（重開過）或已經換成 K2，都不能當成 ``.env`` 還有."""
    home, _container, touka = await connected(tmp_path, monkeypatch)
    await touka.rotation.start(now=home.now)
    home.set_env(**{line: value})
    home.now += 700
    with pytest.raises((error, OAuthKeyRotationError)):
        await touka.rotation.maintain(now=home.now)
    assert await phase(touka) == Phase.DUAL_READ_NEW_WRITE
    assert await token_of(touka, home.now) == "access-one"


@pytest.mark.parametrize("text", [NO_KEYS, TEMPLATE], ids=["no line", "empty line"])
async def test_a_key_only_in_the_container_is_never_changed(tmp_path, monkeypatch, text):
    """``.env`` 不隨容器保留時，新金鑰會和用它加密的資料一起消失."""
    home, container, touka = await key_only_in_the_container(tmp_path, monkeypatch, text)
    before, begun = home.env_text(), []
    monkeypatch.setattr(touka.store, "begin_key_rotation", lambda **kwargs: begun.append(kwargs))
    with pytest.raises(OAuthKeyUnavailableError):
        await touka.rotation.start(now=home.now)
    assert begun == []
    assert home.env_text() == before
    home.now += 1000
    assert await token_of(await home.boot(container), home.now) == "access-one"


async def test_a_change_that_began_with_such_a_key_goes_back(tmp_path, monkeypatch):
    home, container, touka = await key_only_in_the_container(tmp_path, monkeypatch)
    await touka.store.begin_key_rotation(
        new_kid="never-saved",
        worker_id="worker",
        now=home.now,
        state_ttl_seconds=600,
        worker_liveness_seconds=900,
    )
    home.now += 1000
    touka = await home.boot(container)
    record = await touka.rotation.status()
    assert (record.phase, record.current_kid) == (Phase.STABLE, "k1")
    assert await token_of(touka, home.now) == "access-one"


@pytest.mark.parametrize("env", ["another key", "a copy from the middle of a change"])
async def test_a_change_never_starts_from_a_file_that_does_not_match(tmp_path, monkeypatch, env):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    if env == "another key":
        home.set_env(**{KEY: new_key("k0")})
    else:
        await touka.rotation.start(now=home.now)
        middle = home.env_text()
        await finish(home, touka)
        home.env_path.write_text(middle, encoding="utf-8")
        home.now += 1000
        touka = await home.boot(home.new_container())
    before = home.env_text()
    with pytest.raises(OAuthKeyRotationError):
        await touka.rotation.start(now=home.now)
    assert await phase(touka) == Phase.STABLE
    assert home.env_text() == before
    assert await token_of(touka, home.now) == "access-one"


async def test_a_change_never_starts_from_a_key_with_other_content(tmp_path, monkeypatch):
    """代號相同、內容被改到：開始換就會把手上好的那把擠掉."""
    home, _container, touka = await connected(tmp_path, monkeypatch)
    home.set_env(**{KEY: slip(home.env())})
    before = home.env_text()
    with pytest.raises(OAuthKeyRotationError):
        await touka.rotation.start(now=home.now)
    assert await phase(touka) == Phase.STABLE
    assert home.env_text() == before
    assert await token_of(touka, home.now) == "access-one"


@pytest.mark.parametrize(
    "mapper",
    [mcp_oauth._raise_mapped_oauth_error, mcp_oauth_workload._raise_mapped_workload_error],
    ids=["user", "workload"],
)
def test_a_file_that_cannot_be_read_is_a_conflict(mapper):
    with pytest.raises(ToukaException) as caught:
        mapper(OAuthKeyFormatError())
    assert caught.value.code == ErrorCode.MCP_OAUTH_KEY_ROTATION_CONFLICT


async def test_the_old_key_stays_in_hand_while_something_needs_it(tmp_path, monkeypatch):
    home, _container, late = await connected(tmp_path, monkeypatch)
    touka = await home.boot(home.new_container())
    await touka.rotation.start(now=home.now)
    await touka.rotation.maintain(now=home.now)
    home.now += 700
    await touka.rotation.maintain(now=home.now)
    assert await phase(touka) == Phase.WORKER_CONVERGE
    await connect(late, home.now, "human-c", "late")
    home.set_env(**{RETIRED: "[]"})
    with pytest.raises(OAuthStoreCorruptionError):
        await touka.rotation.maintain(now=home.now + 5)
    assert await token_of(touka, home.now + 5, "human-c") == "access-late"


@pytest.mark.parametrize("env", ["another key", "other content", "old key still there"])
async def test_a_workload_change_never_starts_from_such_a_file(tmp_path, monkeypatch, env):
    home = Home(tmp_path, monkeypatch)
    touka = await home.boot_workload(home.new_container())
    good = home.env(WORKLOAD_KEYS[0])
    home.set_env(
        **{
            "another key": {WORKLOAD_KEYS[0]: new_key("k0")},
            "other content": {WORKLOAD_KEYS[0]: slip(good)},
            "old key still there": {WORKLOAD_KEYS[1]: json.dumps([new_key("k0")])},
        }[env]
    )
    before = home.env_text()
    for step in (touka.rotation.start, touka.rotation.maintain):  # 按重試也會先跑 maintain
        with pytest.raises(OAuthKeyRotationError):
            await step(now=home.now)
    assert await phase(touka) == Phase.STABLE
    assert touka.rotation._mutation_coordinator.pending_fence_id is None
    assert touka.store._keyring.current.serialize() == good
    assert home.env_text() == before
    await touka.aclose()


@pytest.mark.parametrize("line", [KEY, RETIRED], ids=["new key", "old key"])
async def test_other_content_during_a_change_waits_for_the_right_key(tmp_path, monkeypatch, line):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    await touka.rotation.start(now=home.now)
    await connect(touka, home.now, "human-b", "two")
    good = home.env(line)
    home.set_env(**{line: slip(good) if line == KEY else json.dumps([slip(json.loads(good)[0])])})
    home.now += 5
    with pytest.raises(OAuthKeyRotationError):
        await touka.rotation.maintain(now=home.now)
    assert await token_of(touka, home.now) == "access-one"
    assert await token_of(touka, home.now, "human-b") == "access-two"
    home.set_env(**{line: good})
    assert (await finish(home, touka)).phase == Phase.STABLE
    assert await token_of(touka, home.now) == "access-one"
    assert await token_of(touka, home.now, "human-b") == "access-two"


# ── .env、容器、資料庫說的不一樣 ──────────────────────


async def test_a_lost_key_is_reported_and_new_sign_ins_work(tmp_path, monkeypatch, caplog):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    old = key_in_hand(touka)
    home.set_env(**{KEY: new_key("other")})
    home.now += 1000
    touka = await home.boot(home.new_container())
    text = warnings_of(caplog)
    assert LOST in text
    assert "other" in text
    assert old in text
    assert home.env() not in text
    assert await token_of(touka, home.now) is None
    await connect(touka, home.now, name="again")
    for _ in range(2):
        home.now += 300
        await touka.rotation.maintain(now=home.now)
    assert await token_of(touka, home.now) == "access-again"


async def test_the_database_decides_between_the_file_and_the_container(
    tmp_path, monkeypatch, caplog
):
    """換完金鑰後有人把舊的 ``.env`` 放回來：只有容器還有現在這把."""
    home, _container, touka = await connected(tmp_path, monkeypatch)
    before = home.env_text()
    await touka.rotation.start(now=home.now)
    await finish(home, touka)
    home.now += 1000
    container = home.new_container()
    home.env_path.write_text(before, encoding="utf-8")
    touka = await home.boot(container)
    text = warnings_of(caplog)
    assert PUT_BACK in text
    assert LOST not in text
    for _ in range(2):
        assert await token_of(touka, home.now) == "access-one"
        await touka.rotation.maintain(now=home.now)


async def test_three_different_keys_use_the_one_in_the_file(tmp_path, monkeypatch, caplog):
    """容器那把也不是資料庫記的：不能拿來用."""
    home, _container, _touka = await connected(tmp_path, monkeypatch)
    home.set_env(**{KEY: new_key("k0")})
    home.now += 1000
    touka = await home.boot(home.new_container(**{KEY: new_key("k9")}))
    assert key_in_hand(touka) == "k0"
    assert LOST in warnings_of(caplog)


async def test_a_damaged_key_in_the_container_does_not_stop_a_good_one(
    tmp_path, monkeypatch, caplog
):
    """``.env`` 已經改好、只是還沒重建容器."""
    home, _container, _touka = await connected(tmp_path, monkeypatch)
    home.set_env(**{KEY: new_key("k0")})
    home.now += 1000
    touka = await home.boot(home.new_container(**{KEY: new_key("k9")[:-5]}))
    assert key_in_hand(touka) == "k0"
    assert LOST in warnings_of(caplog)


async def test_a_slip_in_the_file_does_not_replace_a_working_key(tmp_path, monkeypatch):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    home.set_env(**{KEY: slip(home.env())})
    await touka.rotation.maintain(now=home.now + 300)
    assert await token_of(touka, home.now) == "access-one"


@pytest.mark.parametrize("line", [KEY, RETIRED], ids=["key", "old key"])
async def test_other_content_under_the_same_name_is_reported(tmp_path, monkeypatch, caplog, line):
    """只重開時容器還留著原本那把，看得出 ``.env`` 的內容被改過；改回來就讀得到."""
    home, container, touka = await connected(tmp_path, monkeypatch)
    name = key_in_hand(touka)
    if line == RETIRED:
        await touka.rotation.start(now=home.now)
    good = home.env(line)
    home.set_env(**{line: slip(good) if line == KEY else json.dumps([slip(json.loads(good)[0])])})
    home.now += 1000
    caplog.clear()
    touka = await home.boot(container)
    assert await token_of(touka, home.now) is None
    [told] = [text for text in warnings_of(caplog).splitlines() if CHANGED in text]
    assert name in told
    for key in (container[KEY], home.env(), *json.loads(home.env(RETIRED))):
        assert key.split(":")[2] not in caplog.text
    home.set_env(**{line: good})
    caplog.clear()
    assert await token_of(await home.boot(container), home.now) == "access-one"
    assert CHANGED not in warnings_of(caplog)


async def test_a_process_that_slept_through_a_change_takes_the_new_key(tmp_path, monkeypatch):
    home, _container, asleep = await connected(tmp_path, monkeypatch)
    home.now += 1000
    touka = await home.boot(home.new_container())
    await touka.rotation.start(now=home.now)
    assert (await finish(home, touka)).phase == Phase.STABLE
    await asleep.rotation.maintain(now=home.now)
    await connect(asleep, home.now, "human-c", "late")
    assert await token_of(touka, home.now, "human-c") == "access-late"


# ── 其他程序、維護 ────────────────────────────────────


async def test_a_process_that_is_gone_holds_the_change_only_while_it_may_live(
    tmp_path, monkeypatch
):
    home, _container, _gone = await connected(tmp_path, monkeypatch)
    home.now += 60
    touka = await home.boot(home.new_container())
    await touka.rotation.start(now=home.now)
    home.now += 700
    assert (await touka.rotation.maintain(now=home.now)).phase == Phase.WORKER_CONVERGE
    home.now += 300
    assert (await touka.rotation.maintain(now=home.now)).phase == Phase.STABLE
    assert await token_of(touka, home.now) == "access-one"


async def test_a_living_process_that_has_not_changed_still_holds_it(tmp_path, monkeypatch):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    await touka.store.report_worker_epoch("other", epoch=1, now=home.now)
    await touka.rotation.start(now=home.now)
    for _ in range(5):
        home.now += 400
        await touka.store.report_worker_epoch("other", epoch=1, now=home.now)
        assert (await touka.rotation.maintain(now=home.now)).phase != Phase.STABLE
    await touka.store.report_worker_epoch("other", epoch=2, now=home.now)
    assert (await touka.rotation.maintain(now=home.now)).phase == Phase.STABLE


@pytest.mark.parametrize("stage", [Phase.STATE_DRAIN, Phase.WORKER_CONVERGE])
async def test_a_late_write_with_the_old_key_is_moved_too(tmp_path, monkeypatch, stage):
    home, _container, late = await connected(tmp_path, monkeypatch)
    touka = await home.boot(home.new_container())
    await touka.rotation.start(now=home.now)
    await touka.rotation.maintain(now=home.now)
    if stage == Phase.WORKER_CONVERGE:
        home.now += 700
        await touka.rotation.maintain(now=home.now)
    assert await phase(touka) == stage
    await connect(late, home.now, "human-c", "late")
    for _ in range(4):
        home.now += 300
        for process in (late, touka):  # 和 run_maintenance 一樣：先清掉過期的登入，再維護
            await process.store.cleanup(now=home.now)
            await process.rotation.maintain(now=home.now)
    assert await phase(touka) == Phase.STABLE
    assert await token_of(touka, home.now, "human-c") == "access-late"


async def test_maintenance_never_takes_back_a_change_being_written(tmp_path, monkeypatch):
    home, _container, touka = await connected(tmp_path, monkeypatch)
    real, rounds = OAuthKeyRingProvider.prepare_rotation, []

    async def with_maintenance(self, **kwargs: Any):
        rounds.append(asyncio.create_task(touka.rotation.maintain(now=home.now)))
        await asyncio.wait(rounds, timeout=0.3)  # 沒有鎖時，那一輪在這裡就跑完了
        return await real(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(OAuthKeyRingProvider, "prepare_rotation", with_maintenance)
        started = await touka.rotation.start(now=home.now)
        await rounds[0]
    assert started.phase == Phase.DUAL_READ_NEW_WRITE
    assert (await touka.rotation.status()).current_kid == key_in_hand(touka)
    assert (await finish(home, touka)).phase == Phase.STABLE


@pytest.mark.parametrize("why", ["one damaged row", "file cannot be written"])
async def test_a_change_on_hold_keeps_the_feature_on(tmp_path, monkeypatch, caplog, why):
    home, container, touka = await connected(tmp_path, monkeypatch)
    await connect(touka, home.now, "human-b", "two")
    await touka.rotation.start(now=home.now)
    if why == "one damaged row":
        [(grant, sealed)] = await home.db(
            "SELECT grant_id, encrypted_payload FROM oauth_grants ORDER BY created_at LIMIT 1"
        )
        broken = json.loads(sealed)
        first = broken["ciphertext"][0]
        broken["ciphertext"] = ("A" if first != "A" else "B") + broken["ciphertext"][1:]
        await home.db(
            "UPDATE oauth_grants SET encrypted_payload = ? WHERE grant_id = ?",
            (json.dumps(broken), grant),
        )
    else:
        monkeypatch.setattr(config, "persist_generated_secrets", lambda _updates: False)
    home.now += 1000
    touka = await home.boot(container)
    assert await token_of(touka, home.now, "human-b") == "access-two"
    assert "OAuth key change is on hold" in warnings_of(caplog)


def bundle_with(observe_clock, cleanup, maintain, sleep) -> McpOAuthRuntimeBundle:
    store = type("Store", (), {"observe_clock": observe_clock, "cleanup": cleanup})()
    rotation = type("Rotation", (), {"maintain": maintain})()
    return McpOAuthRuntimeBundle(
        runtime=None,
        outbound=None,
        store=store,
        rotation=rotation,
        clock=lambda: 1.0,
        sleeper=sleep,
    )


async def test_one_failed_round_does_not_end_maintenance(caplog):
    done, naps = [], []
    error = aiosqlite.OperationalError("detail that may hold a value")

    async def clock_ok(_self, **_kwargs: Any):
        return True

    async def cleanup(_self, **_kwargs: Any):
        done.append("cleanup")
        if len(done) == 1:
            raise error

    async def maintain(_self, **_kwargs: Any):
        done.append("maintain")

    async def sleep(_seconds):
        naps.append(1)
        if len(naps) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await bundle_with(clock_ok, cleanup, maintain, sleep).run_maintenance()
    assert done == ["cleanup", "cleanup", "maintain"]
    assert "OperationalError" in caplog.text
    assert "detail that may hold" not in caplog.text


async def test_cancelling_a_round_ends_maintenance():
    async def cancelled(_self, **_kwargs: Any):
        raise asyncio.CancelledError

    async def sleep(_seconds):
        pytest.fail("still running after it was cancelled")

    with pytest.raises(asyncio.CancelledError):
        await bundle_with(cancelled, cancelled, cancelled, sleep).run_maintenance()


async def test_a_clock_that_went_back_is_reported(tmp_path, monkeypatch, caplog):
    home, _container, touka = await connected(tmp_path, monkeypatch)

    async def sleep(_seconds):
        raise asyncio.CancelledError

    touka.clock, touka.sleeper = (lambda: home.now - 10), sleep
    with pytest.raises(asyncio.CancelledError):
        await touka.run_maintenance()
    assert "The clock went back" in warnings_of(caplog)
    assert await token_of(touka, home.now) is None


# ── 金鑰不能從旁邊漏出去 ──────────────────────────────


@pytest.mark.parametrize("name", [PHASE, EPOCH])
async def test_two_lines_run_together_never_show_the_key(tmp_path, monkeypatch, name):
    home, container, _touka = await connected(tmp_path, monkeypatch)
    home.set_env(**{name: home.env(name)})  # 移到最後一行
    pasted = new_key("pasted")
    home.env_path.write_text(f"{home.env_text().rstrip()}{KEY}={pasted}\n", encoding="utf-8")
    home.now += 1000
    with pytest.raises(OAuthKeyFormatError) as caught:
        await home.boot(container)
    shown, error = "", caught.value
    while error is not None:  # 和 logger.exception 印出來的一串相同
        shown += str(error)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    assert pasted.split(":")[2] not in shown


def test_printing_the_key_set_shows_no_key():
    assert "secret-part" not in repr(keyring.OAuthKeySet("v1:k1:secret-part", "[]", "stable", "1"))


@pytest.mark.parametrize("step", ["writing", "replacing", "setting permissions"])
def test_a_failed_save_leaves_no_copy_of_the_file(tmp_path, monkeypatch, step):
    """唯讀的 ``.env``（Windows 換不掉、也刪不掉唯讀檔）或磁碟滿：旁邊不能留下帶金鑰的暫存檔."""
    home = Home(tmp_path, monkeypatch)
    home.set_env(**{KEY: new_key("k1")})
    home.env_path.chmod(stat.S_IREAD)
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.exists() and not self.stat().st_mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "read-only", str(self))
        real_unlink(self, missing_ok=missing_ok)

    def refuse(*_args: Any) -> None:
        raise OSError(errno.ENOSPC, "refused")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        broken = {"writing": (os, "fsync"), "replacing": (Path, "replace")}
        patch.setattr(*broken.get(step, (Path, "chmod")), refuse)
        assert not config.persist_generated_secrets({KEY: new_key("k2")})
    home.env_path.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert [file.name for file in home.env_path.parent.iterdir()] == [".env"]
    assert ":k1:" in home.env()


async def test_the_stand_in_home_leaves_nothing_behind(tmp_path):
    """留下一把金鑰的話，之後跑的備份測試會看到它（檔案順序每次不同）."""

    def everywhere() -> dict[str, Any]:
        constants = {f"config.{name}": getattr(config, name, None) for name in KEYS}
        settings = {f"settings.{k}": v for k, v in config.settings.model_dump().items()}
        return {**config.get_full_env(), **settings, **constants}

    before = everywhere()
    with pytest.MonkeyPatch.context() as patch:
        await provider(Home(tmp_path / "one", patch)).load()
    with pytest.MonkeyPatch.context() as patch:
        home = Home(tmp_path / "two", patch)
        await home.boot(home.new_container())
        await (await home.boot_workload(home.new_container())).aclose()
    after = everywhere()
    names = before.keys() | after.keys()  # 只印名稱，不印值
    assert [name for name in names if before.get(name) != after.get(name)] == []
