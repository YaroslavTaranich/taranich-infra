"""Export only service resource settings from the checked Compose models."""
import json
from pathlib import Path
import runpy

ROOT = Path(__file__).resolve().parents[2]
MIB = 1024**2
LOG = {"driver": "local", "options": {"max-size": "10m", "max-file": "3"}}
JOBS = {"stage": {"migrate", "db-init", "storage-init"}, "smeta": {"migrate"}}


def limits(spec):
    memory = int(spec["mem_limit"])
    cpu = float(spec["cpus"])
    if memory % MIB or not 64 <= memory // MIB <= 1024 or not 0 < cpu <= 1 or spec["logging"] != LOG:
        raise ValueError("invalid memory, CPU or rotation")
    return {"mem_limit": f"{memory // MIB}m", "cpus": cpu, "logging": LOG}


def profiles():
    lab = runpy.run_path(str(ROOT/"scripts/i3"))
    stand = lab["Stand"]("monino-i2-test")
    result = {}
    for product in lab["PROJECTS"]:
        model = json.loads(stand.compose(product, "config", "--format", "json"))
        lab["validate"](product, model, stand.prefix+"-"+product, stand.edges[product], stand.integration)
        result[product] = {name: limits(spec) for name, spec in model["services"].items()}
    env = dict(lab["BASE"], HTTP_PORT="18080", HTTPS_PORT="18443", MANAGER_BASIC_AUTH_HASH="fixture",
               MONINO_EDGE="monino", STAGE_EDGE="stage", SMETA_EDGE="smeta")
    config = lab["execute"](["docker", "compose", "--env-file", "/dev/null", "-p", "ti8-settings",
                             "-f", str(ROOT/"platform/proxy/compose.local.yaml"),
                             "config", "--format", "json"], env)
    result["proxy"] = {"caddy": limits(json.loads(config)["services"]["caddy"])}
    # The existing installation has a separate proxy, ACME companion and private pgAdmin.
    legacy = dict(result["monino"])
    for name, memory, cpu in [("pgadmin", 384, .5), ("reverse-proxy", 192, .5), ("letsencrypt", 128, .35)]:
        legacy[name] = limits(dict(mem_limit=memory*MIB, cpus=cpu, logging=LOG))
    result["legacy"] = legacy
    result["pgadmin"] = {"pgadmin": legacy["pgadmin"]}
    return result


def budget(models):
    resident = 0
    bursts = []
    for product, services in models.items():
        if product == "legacy":
            continue
        for name, spec in services.items():
            memory = int(spec["mem_limit"][:-1])
            if name in JOBS.get(product, set()):
                bursts.append(memory)
            else:
                resident += memory
    if resident + max(bursts) + 1280 > 8192:
        raise ValueError("insufficient host reserve for one job")
    return resident, max(bursts)


if __name__ == "__main__":
    result = profiles()
    budget(result)
    print(json.dumps({k: {"services": v} for k, v in result.items()}, sort_keys=True))
