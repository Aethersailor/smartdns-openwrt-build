import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from plan import api, manifest, openwrt_release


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


def sign_packages(directory, artifacts, row, source, existing, apk, key, pubkey):
    luci_artifact = row.get("luci_artifact")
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


def release_assets(repository, tag, source, builds, directory, pubkey):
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
    return [
        *sorted(directory.glob("*.apk")),
        directory / "manifest.json",
        directory / "SHA256SUMS",
        pubkey,
    ]


def release_details(repository, tag):
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", repository, "--json", "apiUrl,isDraft"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode:
        if "release not found" in result.stderr.lower():
            return None
        raise RuntimeError(result.stderr.strip())
    release_id = json.loads(result.stdout)["apiUrl"].rsplit("/", 1)[1]
    return api(f"repos/{repository}/releases/{release_id}")


def publish_release(repository, tag, source, builds, directory, pubkey):
    assets = release_assets(repository, tag, source, builds, directory, pubkey)
    expected = {path.name: f"sha256:{digest(path)}" for path in assets}
    title = f'SmartDNS {source["core"]["version"]} for OpenWrt'
    options = ("--repo", repository, "--title", title, "--notes-file", str(directory / "release.md"))
    draft = release_details(repository, tag)
    if draft is None:
        gh("release", "create", tag, *options, "--target", os.environ["GITHUB_SHA"], "--draft")
        draft = release_details(repository, tag)
    if not draft["draft"]:
        raise ValueError(f"{tag} is already published")

    uploaded = {asset["name"]: asset.get("digest") for asset in draft["assets"] if asset["state"] == "uploaded"}
    missing = [str(path) for path in assets if uploaded.get(path.name) != expected[path.name]]
    if missing:
        gh("release", "upload", tag, *missing, "--repo", repository, "--clobber")
    draft = api(f'repos/{repository}/releases/{draft["id"]}')
    uploaded = {asset["name"]: asset.get("digest") for asset in draft["assets"] if asset["state"] == "uploaded"}
    if uploaded != expected:
        raise ValueError(f"The draft for {tag} does not match the verified asset set")
    gh("release", "edit", tag, *options, "--draft=false", "--latest")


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
    if existing and base64.b64decode(existing["content"]) == content.encode():
        return False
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
    return True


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

    previous = manifest(repository)
    source = {**previous["source"], "luci": built_plan["source"]["luci"]}
    version = openwrt_release()
    if built["version"] != version:
        raise ValueError(f"Run {run_id} must use the SDK for OpenWrt {version}")
    release_builds = {name: row for name, row in previous["builds"].items() if row["version"] == version}
    if not release_builds or source.get("tag") != built_plan["source"]["tag"]:
        raise ValueError("The LuCI artifact must match the current SmartDNS release")
    if previous["source"].get("luci") not in (built_plan["previous"]["source"].get("luci"), source["luci"]):
        raise ValueError("The published LuCI source changed since this build")
    luci_artifact = {"id": built["id"], "sdk": built["sdk"]["revision"], "workflow": run["html_url"]}
    artifact = built.get("artifact", f'openwrt-{built["id"]}')
    matrix = [
        {
            **row,
            "id": f'{row["version"]}-{row["arch"]}',
            "components": ["luci"],
            "artifact": artifact,
            "luci_artifact": luci_artifact,
        }
        for row in release_builds.values()
    ]
    print(f'Reusing LuCI APKs from run {run_id} for {len(matrix)} existing {source["tag"]} entries')
    return {"source": source, "previous": previous, "matrix": matrix, "required": list(release_builds)}


def stage_updates(repository, plan, builds, directory, apk, key, pubkey, reuse_luci_run):
    if not plan["matrix"]:
        return {}
    artifacts = Path("artifacts").resolve()
    if reuse_luci_run:
        available = {path.name for path in artifacts.iterdir() if path.is_dir()}
    else:
        run_id = os.environ["GITHUB_RUN_ID"]
        listing = api(f"repos/{repository}/actions/runs/{run_id}/artifacts?per_page=100")
        available = {item["name"] for item in listing["artifacts"] if not item["expired"]}

    staged = {}
    for row in plan["matrix"]:
        name = row["artifact"]
        if name not in available:
            print(f'Deferred {row["id"]}: no successful build artifact')
            continue
        target = directory / row["id"]
        target.mkdir()
        build = f'{row["version"]}/{row["arch"]}'
        try:
            if not reuse_luci_run:
                gh("run", "download", run_id, "--repo", repository, "--name", name, "--dir", str(artifacts / name))
            staged[build] = sign_packages(
                target, artifacts / name, row, plan["source"], builds.get(build, {}), apk, key, pubkey,
            )
        except (ValueError, subprocess.CalledProcessError) as error:
            print(f'Deferred {row["id"]}: {error}')
    return staged


def publishable_updates(required, existing, staged):
    available = {**existing, **staged}
    # The feed shares LuCI APKs across both architectures.
    if not all(target in available for target in required):
        return {}
    if any(available[target]["source"] != available[required[0]]["source"] for target in required):
        return {}
    return staged


def carry_forward(repository, previous_tag, builds, directory, apk, pubkey):
    packages = {package["asset"]: package["sha256"] for row in builds.values() for package in row["packages"].values()}
    paths = [directory / name for name in packages]
    missing = [part for path in paths if not path.is_file() for part in ("--pattern", path.name)]
    if missing:
        gh("release", "download", previous_tag, *missing, "--repo", repository, "--dir", str(directory))
    for path in paths:
        if digest(path) != packages[path.name]:
            raise ValueError(f"{path.name} does not match the verified package digest")
    subprocess.run([apk, "--keys-dir", str(pubkey.parent), "verify", *paths], check=True)


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    signing_key = os.environ.pop("APK_SIGNING_KEY", "")
    reuse_luci_run = os.environ.get("REUSE_LUCI_RUN")
    plan = (
        plan_from_luci_run(repository, reuse_luci_run)
        if reuse_luci_run
        else json.loads(Path("plan.json").read_text(encoding="utf-8"))
    )
    source = plan["source"]
    previous = plan["previous"]
    previous_tag = previous["release_tag"]
    published = False
    if plan["matrix"]:
        builds = {}
        if previous["source"].get("tag") == source["tag"]:
            builds = {name: previous["builds"][name] for name in plan["required"] if name in previous["builds"]}
        published = build_release(repository, plan, builds, signing_key, reuse_luci_run)
    if not published and previous_tag:
        published = record_publication(
            repository, publication_record(repository, previous_tag, previous["source"], previous["builds"]),
        )
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as stream:
            print(f'published={str(published).lower()}', file=stream)


def build_release(repository, plan, builds, signing_key, reuse_luci_run):
    source = plan["source"]
    previous_tag = plan["previous"]["release_tag"]
    runner = Path(os.environ["RUNNER_TEMP"])
    pubkey = Path("smartdns-openwrt-build.pem").resolve()
    apk = runner / "apk.static"
    with TemporaryDirectory(dir=runner) as temporary:
        work = Path(temporary)
        key = work / "private.pem"
        key.touch(mode=0o600)
        key.write_text(signing_key + "\n", encoding="utf-8")
        public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout"], text=True)
        if public.strip() != pubkey.read_text(encoding="utf-8").strip():
            raise ValueError("Signing key and published public key differ")

        staged = stage_updates(repository, plan, builds, work, apk, key, pubkey, reuse_luci_run)
        updates = publishable_updates(plan["required"], builds, staged)
        for name in staged.keys() - updates.keys():
            print(f"Deferred {name}: waiting for a matching package set")
        if not updates:
            return False
        complete = {**builds, **updates}
        generation = {name: {k: v for k, v in row.items() if k != "workflow"} for name, row in complete.items()}
        fingerprint = hashlib.sha256(json.dumps(generation, sort_keys=True).encode()).hexdigest()[:16]
        tag = f'{source["tag"]}-openwrt-{fingerprint}'
        if tag == previous_tag:
            return False

        directory = work / "release"
        directory.mkdir()
        for name in updates:
            row = updates[name]
            for path in (work / f'{row["version"]}-{row["arch"]}').glob("*.apk"):
                shutil.move(path, directory / path.name)
        carry_forward(repository, previous_tag, complete, directory, apk, pubkey)
        publish_release(repository, tag, source, complete, directory, pubkey)
    record_publication(repository, publication_record(repository, tag, source, complete))
    return True


if __name__ == "__main__":
    main()
