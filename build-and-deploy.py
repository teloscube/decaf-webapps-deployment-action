#!/usr/bin/env python3

import argparse
import json
import os
import re
import shlex
import subprocess
from pathlib import Path


def positive_whole_number(value):
    if not re.fullmatch(r"[1-9][0-9]{0,3}", value):
        raise argparse.ArgumentTypeError(f"keep_assets_days must be a positive whole number of at most 4 digits, got '{value}'")
    return int(value)


parser = argparse.ArgumentParser(description="Build and deploy DECAF App")

parser.add_argument(
    "-n",
    "--app-name",
    action="store",
    help="Name of the app to build",
    required=True,
)

parser.add_argument(
    "-s",
    "--segment",
    action="append",
    help="Segment to build\nE.g: production, staging or v0.1.0",
    required=True,
)

parser.add_argument(
    "-H",
    "--deploy-host",
    help="Deploy host",
    required=True,
)

parser.add_argument(
    "-U",
    "--deploy-user",
    help="Deploy user",
    required=True,
)

parser.add_argument(
    "-P",
    "--deploy-port",
    help="Deploy port (default: 22)",
    required=True,
    default="22",
)

parser.add_argument("--sentry-org", required=False)
parser.add_argument("--sentry-project", required=False)
parser.add_argument("--sentry-token", required=False)

parser.add_argument('--build-folder', required=False, default="build")
parser.add_argument('--build-script', required=False, default="build")
parser.add_argument('--keep-assets-days', required=False, type=positive_whole_number)

args = parser.parse_args()

DEPLOY_HOST = args.deploy_host
DEPLOY_USER = args.deploy_user
DEPLOY_PORT = args.deploy_port

SENTRY_AUTH_TOKEN = args.sentry_token
SENTRY_ORG = args.sentry_org
SENTRY_PROJECT = args.sentry_project

segments = args.segment  # ['production', 'staging', 'v0.0.1']
app_name = args.app_name  # 'some-report-app'
build_folder = args.build_folder # default is 'build'
build_script = args.build_script # default is 'build'
keep_assets_days = args.keep_assets_days # default is None: old assets are deleted on deploy

def get_version_from_package_json():
    with open("package.json", "r") as f:
        data = f.read()
        data_json = json.loads(data)
        return data_json["version"]

def get_packager():
    if os.path.exists("yarn.lock"):
        return "yarn"
    if os.path.exists("pnpm-lock.yaml"):
        return "pnpm"
    else:
        return "npm"

def check_reserved_names(out_path):
    """Stop when the build has files with the names of the action's own list: one of the two would be lost."""
    for name in (".in-use", ".in-use.new"):
        if os.path.lexists(f"{out_path}/assets/{name}"):
            raise Exception(f"assets/{name} is the name of a file that keep_assets_days needs. Rename it in the build.")

def run_in_remote_assets(remote_path, script, stdin=b""):
    """Run a shell script inside the remote assets folder. Does nothing if the folder is not there."""
    assets_path = shlex.quote(f"{remote_path}/assets")
    guard = f"set -eu; if [ -L {assets_path} ] || [ ! -d {assets_path} ]; then exit 0; fi; cd {assets_path}"
    subprocess.run(
        [
            "ssh",
            "-o",
            "StrictHostKeyChecking=no",
            "-p",
            DEPLOY_PORT,
            f"{DEPLOY_USER}@{DEPLOY_HOST}",
            f"{guard}\n{script}",
        ],
        input=stdin,
        check=True,
    )

def mark_live_assets(remote_path):
    """Set the time of the live release's assets to now, the moment they start to be replaced."""
    # .in-use exists only after a complete deploy. Without it any file may be live, so all of them count.
    run_in_remote_assets(
        remote_path,
        """
if [ -f .in-use ] && [ ! -L .in-use ]; then
    xargs -0 -r touch -ch < .in-use
else
    find . ! -type d -exec touch -ch {} +
fi
rm -f .in-use .in-use.new
""",
    )

def prune_old_assets(remote_path, out_path, days):
    """Record the assets of the new release and delete the ones out of use for more than the given days."""
    assets = Path(out_path, "assets")
    names = [os.fsencode(f"./{path.relative_to(assets)}") for path in assets.rglob("*") if path.is_symlink() or not path.is_dir()]
    in_use = b"".join(name + b"\0" for name in names)
    # The size check stops a list cut short by a lost connection from exposing current files to the prune.
    run_in_remote_assets(
        remote_path,
        f"""
cat > .in-use.new
[ "$(wc -c < .in-use.new)" -eq {len(in_use)} ]
xargs -0 -r touch -ch < .in-use.new
find . ! -type d -mtime +{days} -delete
mv -f .in-use.new .in-use
""",
        stdin=in_use,
    )

packager = get_packager()


# https://docs.python.org/3/library/subprocess.html#module-subprocess
subprocess.run([packager, "install"], check=True)

deploy_urls = []

for segment in segments:
    print(f"Starting for {segment}...")
    ## Set URL path:
    url_path = f"/webapps/{app_name}/{segment}"

    ## Set output path:
    out_path = f"dist{url_path}/"

    print("Building...")

    ## Start building:
    subprocess.run(
        [packager, "run", build_script], env={**os.environ, "PUBLIC_URL": url_path}, check=True
    )

    subprocess.run(["mkdir", "-p", out_path], check=True)

    if os.path.exists(build_folder) and os.listdir(build_folder):
        subprocess.run(f"cp -R {build_folder}/** {out_path}", check=True, shell=True)
    
    if not os.path.exists(f"{out_path}") or not os.listdir(f"{out_path}"):
        raise Exception("Dist folder not found or empty. Aborting.")

    # upload release to sentry
    if SENTRY_ORG and SENTRY_PROJECT and SENTRY_AUTH_TOKEN:
        print("Uploading release to Sentry...")
        version = get_version_from_package_json()
        cmd_base = ["npx", "sentry-cli", "releases"]
        env = {
            "SENTRY_ORG": SENTRY_ORG,
            "SENTRY_PROJECT": SENTRY_PROJECT,
            "SENTRY_AUTH_TOKEN": SENTRY_AUTH_TOKEN,
        }
        cmds = [
            cmd_base + ["new", version],
            cmd_base + ["files", version, "upload-sourcemaps", out_path],
            cmd_base + ["finalize", version],
        ]
        for cmd in cmds:
            subprocess.run(cmd, check=True, env={**os.environ, **env})

    ## Deploy:
    print("Deploying...")

    remote_path = f"/data/websites/{DEPLOY_HOST}/htdocs{url_path}"
    keep_assets_args = []
    if keep_assets_days:
        check_reserved_names(out_path)
        mark_live_assets(remote_path)
        keep_assets_args = ["--filter=P /assets/***"]

    subprocess.run(
        [
            "rsync",
            "-avzr",
            "--delete",
            *keep_assets_args,
            f"--rsync-path=mkdir -p {remote_path} && rsync",
            f"-e ssh -o StrictHostKeyChecking=no -p {DEPLOY_PORT}",
            out_path,
            f"{DEPLOY_USER}@{DEPLOY_HOST}:{remote_path}",
        ],
        check=True,
    )

    if keep_assets_days:
        prune_old_assets(remote_path, out_path, keep_assets_days)

    deploy_urls.append(url_path)


## Set url paths:
name = 'urlpaths'
value = '||'.join(deploy_urls)

with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
    print(f"{name}={value}", file=f)

print("Done!")
