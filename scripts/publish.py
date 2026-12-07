import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from plan import api, manifest


PACKAGE_COMPONENTS = {
    "smartdns": "core",
    "luci-app-smartdns": "luci",
    "luci-i18n-smartdns-zh-cn": "luci",
    "smartdns-ui": "ui",
}


def gh(*args):
    subprocess.run(["gh", *args], check=True)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package_name(filename):
    match = re.fullmatch(r"(.+?)-[0-9][^/]*\.apk", filename)
    if not match or match.group(1) not in PACKAGE_COMPONENTS:
        raise ValueError(f"Unexpected APK filename: {filename}")
    return match.group(1)


def sign_packages(directory, row, source, existing, apk, key, pubkey):
    luci_artifact = row.get("luci_artifact")
    artifact_id = luci_artifact["id"] if luci_artifact else row["id"]
    artifacts = Path("artifacts", f"openwrt-{artifact_id}")
    files = sorted(artifacts.glob("*.apk"))
    rebuilt = {package_name(path.name): path for path in files}
    expected = {name for name, component in PACKAGE_COMPONENTS.items() if component in row["components"]}
    if set(rebuilt) != expected or len(files) != len(expected):
        raise ValueError(f"Expected {sorted(expected)} in {artifacts}, found {[path.name for path in files]}")

    packages = dict(existing.get("packages", {}))
    signed = []
    for name, package in rebuilt.items():
        version = package.name.removeprefix(f"{name}-").removesuffix(".apk")
        component = source[PACKAGE_COMPONENTS[name]]
        if name != "luci-i18n-smartdns-zh-cn" and version != f'{component["version"]}-r{component["revision"]}':
            raise ValueError(f'{row["id"]}: {package.name} differs from the planned version')
        target = directory / f'openwrt-{row["id"]}-{name}.apk'
        shutil.copyfile(package, target)
        subprocess.run([apk, "--allow-untrusted", "adbsign", "--sign-key", key, target], check=True)
        packages[name] = {"asset": target.name, "version": version, "sha256": digest(target)}
        if luci_artifact:
            packages[name]["build"] = luci_artifact
        signed.append(target)

    if set(packages) != set(PACKAGE_COMPONENTS):
        raise ValueError(f'{row["id"]} does not contain the four expected packages')
    subprocess.run([apk, "--keys-dir", str(pubkey.parent), "verify", *signed], check=True)
    return {
        "arch": row["arch"],
        "target": row["target"],
        "version": row["version"],
        "sdk": row["sdk"],
        "source": {**existing["source"], "luci": source["luci"]} if luci_artifact else source,
        "workflow": f'{os.environ["GITHUB_SERVER_URL"]}/{os.environ["GITHUB_REPOSITORY"]}/actions/runs/{os.environ["GITHUB_RUN_ID"]}',
        "packages": packages,
    }


def publish_release(repository, tag, source, builds, directory, pubkey):
    (directory / "manifest.json").write_text(
        json.dumps({"source": source, "builds": builds}, indent=2) + "\n", encoding="utf-8"
    )
    packages = [package for build in builds.values() for package in build["packages"].values()]
    (directory / "SHA256SUMS").write_text(
        "".join(
            f'{package["sha256"]}  {package["asset"]}\n'
            for package in sorted(packages, key=lambda package: package["asset"])
        ),
        encoding="utf-8",
    )
    base_url = f"https://github.com/{repository}/releases/download/{tag}"
    notes = [
        f'对应 [SmartDNS {source["tag"]}](https://github.com/pymumu/smartdns/releases/tag/{source["tag"]})。',
        "",
        "| OpenWrt | 软件包架构 | SDK 修订 | 本体 | LuCI | 简体中文 | WebUI |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for _, record in sorted(builds.items()):
        links = " | ".join(
            f'[{record["packages"][name]["version"]}]({base_url}/{record["packages"][name]["asset"]})'
            for name in PACKAGE_COMPONENTS
        )
        notes.append(
            f'| {record["version"]} | `{record["arch"]}` | `{record["sdk"]["revision"]}` | {links} |'
        )
    notes += [
        "",
        f"[构建来源]({base_url}/manifest.json) · [SHA-256]({base_url}/SHA256SUMS) · [签名公钥]({base_url}/{pubkey.name})",
    ]
    body = directory / "release.md"
    body.write_text("\n".join(notes) + "\n", encoding="utf-8")
    assets = [
        *map(str, sorted(directory.glob("*.apk"))),
        str(directory / "manifest.json"),
        str(directory / "SHA256SUMS"),
        str(pubkey),
    ]
    title = f'SmartDNS {source["core"]["version"]} for OpenWrt'
    exists = subprocess.run(["gh", "release", "view", tag, "--json", "tagName"], capture_output=True)
    if exists.returncode:
        if b"release not found" not in exists.stderr.lower():
            raise RuntimeError(exists.stderr.decode())
        gh("release", "create", tag, *assets, "--target", os.environ["GITHUB_SHA"], "--title", title,
           "--notes-file", str(body), "--latest")
    else:
        gh("release", "upload", tag, *assets, "--clobber")
        gh("release", "edit", tag, "--title", title, "--notes-file", str(body), "--latest")


def publication_record(repository, tag, source, builds):
    return {
        "tag": tag,
        "source": source,
        "manifest": f"https://github.com/{repository}/releases/download/{tag}/manifest.json",
        "packages": {
            name: {"sdk": record["sdk"]["revision"], "apk": record["packages"]}
            for name, record in builds.items()
        },
    }


def record_publication(repository, published):
    endpoint = f"repos/{repository}/contents/published.json"
    existing = api(endpoint, missing=True)
    content = json.dumps(published, indent=2, sort_keys=True) + "\n"
    payload = {
        "message": "build: record published SmartDNS APKs",
        "content": base64.b64encode(content.encode()).decode(),
    }
    if existing:
        payload["sha"] = existing["sha"]
    subprocess.run(
        ["gh", "api", "--method", "PUT", endpoint, "--input", "-", "--jq", ".commit.sha"],
        input=json.dumps(payload),
        text=True,
        check=True,
    )


def plan_from_luci_run(repository, run_id):
    if not run_id.isascii() or not run_id.isdecimal():
        raise ValueError("Expected a numeric LuCI Actions run ID")
    run = api(f"repos/{repository}/actions/runs/{run_id}")
    if run["path"] != ".github/workflows/build.yml" or run["conclusion"] != "success":
        raise ValueError(f"Run {run_id} is not a successful SmartDNS build")
    artifacts = Path("artifacts")
    gh("run", "download", run_id, "--repo", repository, "--dir", str(artifacts))
    built_plan = json.loads((artifacts / "build-plan" / "plan.json").read_text(encoding="utf-8"))
    built, = built_plan["matrix"]
    if built["components"] != ["luci"]:
        raise ValueError(f"Run {run_id} did not build just the LuCI packages")

    previous = manifest(repository, None)
    source = {**previous["source"], "luci": built_plan["source"]["luci"]}
    if not previous["builds"] or source.get("tag") != built_plan["source"]["tag"]:
        raise ValueError("The LuCI artifact must match the current SmartDNS release")
    if previous["source"].get("luci") not in (built_plan["previous"]["source"].get("luci"), source["luci"]):
        raise ValueError("The published LuCI source changed since this build")
    luci_artifact = {"id": built["id"], "sdk": built["sdk"]["revision"], "workflow": run["html_url"]}
    matrix = [
        {
            **row,
            "id": f'{row["version"]}-{row["arch"]}',
            "components": ["luci"],
            "luci_artifact": luci_artifact,
        }
        for row in previous["builds"].values()
    ]
    print(f'Reusing LuCI APKs from run {run_id} for {len(matrix)} existing {source["tag"]} entries')
    return {"source": source, "previous": previous, "matrix": matrix}


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    reuse_luci_run = os.environ.get("REUSE_LUCI_RUN")
    plan = (
        plan_from_luci_run(repository, reuse_luci_run)
        if reuse_luci_run
        else json.loads(Path("plan.json").read_text(encoding="utf-8"))
    )
    source = plan["source"]
    runner = Path(os.environ["RUNNER_TEMP"])
    pubkey = Path("smartdns-openwrt-build.pem").resolve()
    apk = runner / "apk.static"
    tag = source["tag"]
    builds = plan["previous"]["builds"]
    with TemporaryDirectory(dir=runner) as temporary:
        work = Path(temporary)
        key = work / "private.pem"
        key.touch(mode=0o600)
        key.write_text(os.environ.pop("APK_SIGNING_KEY") + "\n", encoding="utf-8")
        public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout"], text=True)
        if public.strip() != pubkey.read_text(encoding="utf-8").strip():
            raise ValueError("Signing key and published public key differ")

        for row in plan["matrix"]:
            build = f'{row["version"]}/{row["arch"]}'
            builds[build] = sign_packages(work, row, source, builds.get(build, {}), apk, key, pubkey)
        publish_release(repository, tag, source, builds, work, pubkey)
    record_publication(repository, publication_record(repository, tag, source, builds))


if __name__ == "__main__":
    main()
