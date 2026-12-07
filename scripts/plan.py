import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen


def api(path, *, accept=None, missing=False):
    command = ["gh", "api", path]
    if accept:
        command += ["-H", f"Accept: {accept}"]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        if missing and "HTTP 404" in result.stderr:
            return None
        raise RuntimeError(result.stderr.strip())
    return result.stdout if accept else json.loads(result.stdout)


def download(url):
    request = Request(url, headers={"User-Agent": "smartdns-openwrt-build"})
    with urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def source_makefile(repo, commit):
    return api(
        f"repos/pymumu/{repo}/contents/Makefile?ref={commit}",
        accept="application/vnd.github.raw+json",
    )


def make_value(makefile, name):
    match = re.search(rf"^{re.escape(name)}\s*:?=\s*([^\s#]+)", makefile, re.MULTILINE)
    if not match:
        raise ValueError(f"Missing {name} in upstream Makefile")
    return match.group(1)


def upstream_core():
    releases = api("repos/pymumu/smartdns/releases?per_page=30")
    tags = {
        release["tag_name"].removeprefix("Release"): release["tag_name"]
        for release in releases
        if not release["draft"]
        and not release["prerelease"]
        and re.fullmatch(r"Release[0-9]+(?:\.[0-9]+)*", release["tag_name"])
    }
    commits = api("repos/pymumu/openwrt-smartdns/commits?path=Makefile&per_page=30")
    core_commits = {}
    recipes = {}
    for commit in commits:
        makefile = source_makefile("openwrt-smartdns", commit["sha"])
        version = make_value(makefile, "PKG_VERSION")
        if version not in tags or version in recipes:
            continue
        if version not in core_commits:
            core_commits[version] = api(f"repos/pymumu/smartdns/commits/{tags[version]}")["sha"]
        if core_commits[version] == make_value(makefile, "PKG_SOURCE_VERSION"):
            recipes[version] = (tags[version], core_commits[version], commit["sha"], makefile)
            if version == max(tags, key=version_key):
                break
    if recipes:
        return recipes[max(recipes, key=version_key)]
    raise RuntimeError("No author packaging recipe matches a published SmartDNS tag")


def version_key(version):
    return tuple(int(part) for part in version.split("."))


def manifest(repository, tag):
    path = "latest" if tag is None else f"tags/{tag}"
    release = api(f"repos/{repository}/releases/{path}", missing=True)
    if release:
        for asset in release["assets"]:
            if asset["name"] == "manifest.json":
                return json.loads(download(f'{asset["browser_download_url"]}?id={asset["id"]}'))
    return {"source": {}, "builds": {}}


def package_revision(previous, version, upstream, identity):
    if previous.get("version") != version:
        return upstream
    return max(upstream, previous["revision"] + (previous["identity"] != identity))


def sources(tag, core_commit, recipe_commit, makefile, previous):
    core_recipe = re.sub(r"^SMARTDNS_WEBUI_.*\n", "", makefile, flags=re.MULTILINE)
    core_id = hashlib.sha256(core_recipe.encode()).hexdigest()
    core_version = make_value(makefile, "PKG_VERSION")
    core_release = int(make_value(makefile, "PKG_RELEASE"))
    webui_commit = make_value(makefile, "SMARTDNS_WEBUI_SOURCE_VERSION")

    luci_commit = api("repos/pymumu/luci-app-smartdns/commits/master")["sha"]
    luci_makefile = source_makefile("luci-app-smartdns", luci_commit)
    luci_version = make_value(luci_makefile, "PKG_VERSION")
    luci_release = int(make_value(luci_makefile, "PKG_RELEASE"))
    return {
        "tag": tag,
        "recipe": recipe_commit,
        "core": {
            "commit": core_commit,
            "identity": core_id,
            "version": core_version,
            "revision": package_revision(previous.get("core", {}), core_version, core_release, core_id),
        },
        "ui": {
            "webui": webui_commit,
            "identity": recipe_commit,
            "version": core_version,
            "revision": package_revision(previous.get("ui", {}), core_version, core_release, recipe_commit),
        },
        "luci": {
            "commit": luci_commit,
            "identity": luci_commit,
            "po_version_prefix": "100.",
            "version": luci_version,
            "revision": package_revision(previous.get("luci", {}), luci_version, luci_release, luci_commit),
        },
    }


def openwrt_release():
    releases = api("repos/openwrt/openwrt/releases?per_page=30")
    versions = [
        release["tag_name"][1:]
        for release in releases
        if not release["draft"]
        and not release["prerelease"]
        and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", release["tag_name"])
        and version_key(release["tag_name"][1:]) >= (25, 12, 0)
    ]
    return max(versions, key=version_key)


def sdk_metadata(version, target):
    section = "snapshots" if version == "snapshot" else f"releases/{version}"
    url = f'https://downloads.openwrt.org/{section}/targets/{target["target"]}/'
    profile = json.loads(download(f"{url}profiles.json"))
    if profile["arch_packages"] != target["arch"]:
        raise ValueError(f"Unexpected package architecture for {target['target']}")
    checksums = download(f"{url}sha256sums")
    fingerprint, archive = next(
        line.split(maxsplit=1)
        for line in checksums.splitlines()
        if re.search(r"\s+\*?openwrt-sdk-\S+\.Linux-x86_64\.tar\.zst$", line)
    )
    feeds = download(f"{url}feeds.buildinfo")
    revision = download(f"{url}version.buildinfo").strip()
    if revision != profile["version_code"]:
        raise ValueError(f"OpenWrt SDK metadata is being updated at {url}")
    return {
        "url": url + archive.lstrip("*"),
        "sha256": fingerprint,
        "revision": revision,
        "feeds": "\n".join(
            line for line in feeds.splitlines() if re.match(r"src-git (?:packages|luci) ", line)
        )
        + "\n",
    }


def discover(repository, target_file, channel, force, *, luci_only=False):
    tag, core_commit, recipe_commit, recipe = upstream_core()
    previous = manifest(repository, tag)
    last_packages = previous["source"] or manifest(repository, None)["source"]
    source = sources(tag, core_commit, recipe_commit, recipe, last_packages)
    targets = json.loads(target_file.read_text(encoding="utf-8"))
    if luci_only:
        # Both LuCI APKs are noarch, so one SDK suffices.
        targets = targets[:1]
        versions = (("release", openwrt_release()),) if channel == "release" else (("snapshot", "snapshot"),)
        component_names = ("luci",)
    else:
        versions = (("release", openwrt_release()), ("snapshot", "snapshot"))
        component_names = ("core", "luci", "ui")

    matrix = []
    for selected, version in versions:
        if not luci_only and previous["builds"] and channel not in ("all", selected):
            continue
        for target in targets:
            sdk = sdk_metadata(version, target)
            key = f'{version}/{target["arch"]}'
            existing = previous["builds"].get(key, {})
            components = [
                name for name in component_names
                if force or existing.get("sdk") != sdk
                or existing.get("source", {}).get(name) != source[name]
            ]
            if components:
                matrix.append({
                    **target,
                    "id": f'{version}-{target["arch"]}',
                    "version": version,
                    "sdk": sdk,
                    "components": components,
                })
    return {"source": source, "previous": previous, "matrix": matrix}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--channel", choices=("all", "release", "snapshot"), default="all")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--luci-only", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("plan.json"))
    args = parser.parse_args()
    plan = discover(args.repository, Path("targets.json"), args.channel, args.force, luci_only=args.luci_only)
    args.output.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    print(f'{plan["source"]["tag"]}: {len(plan["matrix"])} SDK builds')
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as stream:
            print(f'build={str(bool(plan["matrix"])).lower()}', file=stream)
            print(f'matrix={json.dumps({"include": plan["matrix"]}, separators=(",", ":"))}', file=stream)
            print(f'source={json.dumps(plan["source"], separators=(",", ":"))}', file=stream)
            rows = plan["matrix"]
            single_artifact = f'openwrt-{rows[0]["id"]}' if len(rows) == 1 else ""
            print(f"single_artifact={single_artifact}", file=stream)


if __name__ == "__main__":
    main()
