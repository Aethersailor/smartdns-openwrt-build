import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from plan import api


PACKAGE_COMPONENTS = {
    "smartdns": "core",
    "smartdns-ui": "ui",
    "luci-app-smartdns": "luci",
    "luci-i18n-smartdns-zh-cn": "luci",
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


def checksums(directory, names):
    return "".join(f"{digest(directory / name)}  {name}\n" for name in sorted(names))


def build_bundle(destination, row, source, tag, apk, key, pubkey):
    new_packages = Path("artifacts", f'openwrt-{row["id"]}')
    with TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temporary:
        directory = Path(temporary)
        if row["reuse"]:
            gh("release", "download", tag, "--pattern", row["reuse"], "--dir", str(directory))
            with ZipFile(directory / row["reuse"]) as archive:
                for name in archive.namelist():
                    if name.endswith(".apk") and PACKAGE_COMPONENTS[package_name(name)] not in row["components"]:
                        (directory / name).write_bytes(archive.read(name))

        for package in new_packages.glob("*.apk"):
            name = package_name(package.name)
            if PACKAGE_COMPONENTS[name] not in row["components"]:
                raise ValueError(f"Unexpected rebuilt package: {package.name}")
            target = directory / package.name
            shutil.copyfile(package, target)
            subprocess.run([apk, "--allow-untrusted", "adbsign", "--sign-key", key, target], check=True)

        packages = sorted(directory.glob("*.apk"))
        expected = {
            f'{name}-{source[component]["version"]}-r{source[component]["revision"]}.apk'
            for name, component in PACKAGE_COMPONENTS.items()
            if name != "luci-i18n-smartdns-zh-cn"
        }
        if len(packages) != 4 or {package_name(path.name) for path in packages} != set(PACKAGE_COMPONENTS):
            raise ValueError(f'{row["id"]} does not contain the four expected packages')
        if not expected.issubset({path.name for path in packages}):
            raise ValueError(f'{row["id"]} package versions differ from the release plan')
        subprocess.run([apk, "--keys-dir", str(pubkey.parent), "verify", *packages], check=True)

        bundle = f'openwrt-{row["id"]}.zip'
        metadata = {
            "bundle": bundle,
            "arch": row["arch"],
            "target": row["target"],
            "version": row["version"],
            "sdk": row["sdk"],
            "source": source,
            "workflow": f'{os.environ["GITHUB_SERVER_URL"]}/{os.environ["GITHUB_REPOSITORY"]}/actions/runs/{os.environ["GITHUB_RUN_ID"]}',
            "packages": {path.name: digest(path) for path in packages},
        }
        with ZipFile(destination / bundle, "w", compression=ZIP_STORED) as archive:
            for path in packages:
                archive.write(path, path.name)
            archive.write(pubkey, pubkey.name)
            archive.writestr("SHA256SUMS", checksums(directory, [path.name for path in packages]))
            archive.writestr("build.json", json.dumps(metadata, indent=2) + "\n")
        metadata["sha256"] = digest(destination / bundle)
        return metadata


def publish_release(repository, tag, source, builds, directory, pubkey, prerelease):
    new_bundles = sorted(directory.glob("*.zip"))
    (directory / "manifest.json").write_text(
        json.dumps({"source": source, "builds": builds}, indent=2) + "\n", encoding="utf-8"
    )
    (directory / "SHA256SUMS").write_text(
        "".join(f'{record["sha256"]}  {record["bundle"]}\n' for record in builds.values()),
        encoding="utf-8",
    )
    base_url = f"https://github.com/{repository}/releases/download/{tag}"
    notes = [
        f'对应 [SmartDNS {source["tag"]}](https://github.com/pymumu/smartdns/releases/tag/{source["tag"]})。',
        "",
        "| OpenWrt | 软件包架构 | SDK 修订 | 下载 |",
        "| --- | --- | --- | --- |",
    ]
    for _, record in sorted(builds.items(), reverse=True):
        bundle = record["bundle"]
        notes.append(
            f'| {record["version"]} | `{record["arch"]}` | `{record["sdk"]["revision"]}` '
            f"| [APK 安装包]({base_url}/{bundle}) |"
        )
    notes += [
        "",
        f"[构建来源]({base_url}/manifest.json) · [SHA-256]({base_url}/SHA256SUMS) · [签名公钥]({base_url}/{pubkey.name})",
    ]
    body = directory / "release.md"
    body.write_text("\n".join(notes) + "\n", encoding="utf-8")
    assets = [*map(str, new_bundles), str(directory / "manifest.json"), str(directory / "SHA256SUMS"), str(pubkey)]
    title = "SmartDNS for OpenWrt Snapshot" if prerelease else f'SmartDNS {source["core"]["version"]} for OpenWrt'
    flags = ["--prerelease", "--latest=false"] if prerelease else ["--latest"]
    exists = subprocess.run(["gh", "release", "view", tag, "--json", "tagName"], capture_output=True)
    if exists.returncode:
        if b"release not found" not in exists.stderr.lower():
            raise RuntimeError(exists.stderr.decode())
        gh("release", "create", tag, *assets, "--target", os.environ["GITHUB_SHA"], "--title", title,
           "--notes-file", str(body), *flags)
    else:
        gh("release", "upload", tag, *assets, "--clobber")
        gh("release", "edit", tag, "--title", title, "--notes-file", str(body), *flags)


def publication_record(repository, tag, source, builds):
    return {
        "tag": tag,
        "source": source,
        "manifest": f"https://github.com/{repository}/releases/download/{tag}/manifest.json",
        "packages": {
            name: {"sdk": record["sdk"]["revision"], "sha256": record["sha256"]}
            for name, record in builds.items()
        },
    }


def record_publication(repository, published):
    endpoint = f"repos/{repository}/contents/published.json"
    existing = api(endpoint, missing=True)
    latest = json.loads(base64.b64decode(existing["content"])) if existing else {}
    latest.update(published)
    content = json.dumps(latest, indent=2, sort_keys=True) + "\n"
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


def main():
    plan = json.loads(Path("plan.json").read_text(encoding="utf-8"))
    repository = os.environ["GITHUB_REPOSITORY"]
    source = plan["source"]
    runner = Path(os.environ["RUNNER_TEMP"])
    pubkey = Path("smartdns-openwrt-build.pem").resolve()
    apk = runner / "apk.static"
    published = {}
    with TemporaryDirectory(dir=runner) as temporary:
        work = Path(temporary)
        key = work / "private.pem"
        key.touch(mode=0o600)
        key.write_text(os.environ.pop("APK_SIGNING_KEY") + "\n", encoding="utf-8")
        public = subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout"], text=True)
        if public.strip() != pubkey.read_text(encoding="utf-8").strip():
            raise ValueError("Signing key and published public key differ")

        for channel in ("release", "snapshot"):
            rows = [row for row in plan["matrix"] if row["channel"] == channel]
            if not rows:
                continue
            snapshot = channel == "snapshot"
            tag = "snapshot" if snapshot else source["tag"]
            destination = work / channel
            destination.mkdir()
            builds = plan["previous"][channel]["builds"]
            for row in rows:
                builds[f'{row["version"]}/{row["arch"]}'] = build_bundle(
                    destination, row, source, tag, apk, key, pubkey
                )
            publish_release(repository, tag, source, builds, destination, pubkey, snapshot)
            published[channel] = publication_record(repository, tag, source, builds)
    record_publication(repository, published)


if __name__ == "__main__":
    main()
