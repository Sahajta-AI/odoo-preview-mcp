"""How many Redis commands the connector spends. Upstash's free plan allows 500,000 a month in all.

On 15 Nov 2026 the plan ran out halfway through the month with only ~4,300 requests, and every sign-in
then failed. The cause: each new server instance, and each token refresh on an instance more than five
minutes old, purged the sign-in store, walking every token kept for 30 days (~550 for a person who uses
Claude daily). Upstash bills each command a script runs, so one purge cost ~600 commands, ~800 times.
"""

from __future__ import annotations

from collections import Counter

import pytest

from sahajta_odoo_mcp.oauth.redis_store import RedisOAuthStore
from test_bad_day import FlakyRedis, make_deployment  # noqa: F401  (make_deployment is a fixture)

# A tool call's own commands (sign-in check, rate limit, usage history, caches), scripts counted once.
TOOL_CALL_BUDGET = 20


@pytest.fixture
def counted(monkeypatch: pytest.MonkeyPatch) -> Counter:
    """Every Redis command any instance sends, by name; a pipeline counts as the commands in it."""
    seen: Counter = Counter()
    run, pipeline = FlakyRedis._run, FlakyRedis.pipeline

    def counting_run(self, name, command, args, kwargs):
        if name != "pipeline":
            seen[name] += 1
        return run(self, name, command, args, kwargs)

    def counting_pipeline(self, *args, **kwargs):
        pipe = pipeline(self, *args, **kwargs)
        execute = pipe.execute

        def execute_counted(*a, **kw):
            for entry in pipe.command_stack:
                seen[str((entry[0] if isinstance(entry, tuple) else entry.args)[0]).lower()] += 1
            return execute(*a, **kw)

        pipe.execute = execute_counted
        return pipe

    monkeypatch.setattr(FlakyRedis, "_run", counting_run)
    monkeypatch.setattr(FlakyRedis, "pipeline", counting_pipeline)
    return seen


@pytest.fixture
def purges(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """When the sign-in store was purged."""
    done: list[float] = []
    purge = RedisOAuthStore.purge

    def recorded(self, now):
        done.append(now)
        return purge(self, now)

    monkeypatch.setattr(RedisOAuthStore, "purge", recorded)
    return done


def test_new_instances_and_refreshes_purge_the_sign_in_store_once_a_day(make_deployment, purges):  # noqa: F811
    env = make_deployment("redis")
    client_id, tokens = env.sign_in()
    for _ in range(20):  # Vercel starts fresh instances all day; each refreshes the person's token
        env.start_instance()
        response = env.refresh(client_id, tokens["refresh_token"])
        assert response.status_code == 200, response.text
        tokens = response.json()
    assert len(purges) == 1, f"purged {len(purges)} times in one day"


def test_a_tool_call_stays_within_its_redis_budget(make_deployment, counted):  # noqa: F811
    env = make_deployment("redis")
    _, tokens = env.sign_in()
    access = tokens["access_token"]
    env.call(access, "odoo_search", model="crm.lead")  # the first call also fills caches
    for tool, args in (("odoo_search", {"model": "crm.lead"}), ("odoo_whoami", {}), ("odoo_read", {"model": "crm.lead", "ids": [100]})):
        before = Counter(counted)
        result = env.call(access, tool, **args)
        assert not result.is_error, result.text
        used = counted - before
        assert sum(used.values()) <= TOOL_CALL_BUDGET, f"{tool} sent {sum(used.values())} Redis commands: {dict(used)}"


def test_the_health_check_says_when_redis_refuses(make_deployment):  # noqa: F811
    env = make_deployment("redis")
    assert env.client.get("/healthz").json()["status"] == "ok"
    env.state_sky.down = True
    response = env.client.get("/healthz")
    assert response.status_code == 503 and response.json()["status"] == "error", response.text
