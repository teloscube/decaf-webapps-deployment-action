# DECAF Web Apps Deployment Action

1. Builds a DECAF Web App based on `branch`, `tag` and `deployment path`.
2. Deploys the built app to the remote server.

## Required Secrets

Set the following secrets in your repository or organization settings:

- `DEPLOY_HOST`: The hostname of the remote server.
- `DEPLOY_USER`: The username of the remote server.
- `DEPLOY_KEY`: The private key of the remote server.

## Required Parameters

- `app_name`: The name of the app to build.
- `remote_host`: The hostname of the remote server.
- `remote_user`: The username of the remote server.
- `remote_key`: The private for the the remote server.

## Optional Parameters

- `sentry_org`: The Sentry organization to use for sourcemap uploading.
- `sentry_project`: The Sentry project to use for sourcemap uploading.
- `sentry_token`: The Sentry token to use for sourcemap uploading.
- `build_folder`: The folder to deploy. Default is `build`.
- `build_script`: The `package.json` script to run for the build, with `PUBLIC_URL` set to the deployment path. Default is `build`.
- `keep_assets_days`: Keep files of older releases under `assets/` for this many days. Default is empty: every deploy deletes them. See below.

## Keeping Old Assets

By default, a deploy deletes every remote file that the new build does not have. This breaks open tabs of an app that loads its pages on demand: the tab still runs the old release and asks for old files, such as `assets/page-3f2a1b.js`, that are gone.

Set `keep_assets_days` to keep them for a while:

```yml
keep_assets_days: 30
```

- The value must be a positive whole number of at most 4 digits. Anything else fails before the build.
- The days count from the deploy that replaced a file, not from the day it was built. A release that was live for 90 days is still kept for 30 days after the next deploy.
- Old files are deleted by the first deploy after that time, so nothing is deleted between deploys. Only full days count: with `30`, a file goes once it has been out of use for 31 full days.
- Files outside `assets/` are deleted as before, and files of the current build are never deleted. If the app has no `assets/` folder, the setting does nothing.
- Use it only if the file names under `assets/` carry a content hash, as Vite does. Otherwise a new release overwrites the old file.
- Removing the setting deletes the old files on the next deploy.
- The action keeps a list of the current files in `assets/.in-use`. If it is missing, for example after a failed deploy, the next deploy treats every file in `assets/` as just replaced.
- The remote server needs the GNU versions of `find`, `touch` and `xargs`, as on any common Linux server.
- Do not let two deploys of the same app and segment run at the same time: give the job a `concurrency` group. Otherwise the list can end up naming the wrong release.

## Deployment Type Arguments

There are four types of deployment: `production`, `staging`, `preview` and `version`.

1. `production` and `staging` are both based on the `main` branch.
2. `version` is also based on the `main` branch but is deployed to a different path (e.g: `v.0.1.0`)
3. `preview` is also a boolean flag. When this is true, the deployment is deployed to a path that is like `preview-XXX` where `XXX` is the pull request number.

## Example Usage

```yml
name: Deploy

on:
  release:
    types: [created]
  pull_request:
  push:
    branches:
      - main
    tags:
      - "*"

jobs:
  build:
    runs-on: ubuntu-18.04

    strategy:
      matrix:
        node-version: [16.x]

    steps:
      - uses: actions/checkout@v1

      - name: Use Node.js ${{matrix.node-version}}
        uses: actions/setup-node@v1
        with:
          node-version: ${{matrix.node-version}}

      - name: "Build and Deploy"
        id: build
        uses: teloscube/decaf-webapps-deployment-action
        with:
          app_name: demo-app
          deployment_domain: "sandbox.dev.decafhub.com"
          production: true
          staging: true
          preview: true
          version: v0.1.0
          remote_host: ${{ secrets.DEPLOY_HOST }}
          remote_user: ${{ secrets.DEPLOY_USER }}
          remote_key: ${{ secrets.DEPLOY_KEY }}
          sentry_org: teloscube
          sentry_project: demo-app
          sentry_token: ${{ secrets.SENTRY_AUTH_TOKEN }}
          build_folder: "build"
          build_script: "build"
          keep_assets_days: 30
```

## Outputs

You can use the following outputs. The values are populated after the action is completed. Normally, you would not need to use these outputs.

- `urlpaths`: The URL paths of the deployed apps separated by `||`. (e.g `/webapps/xxx/production||/webapps/xxx/staging||/webapps/xxx/preview-42`)

Example usage of the output values (Assuming the id of the step is `build`):

```yml
${{ steps.build.outputs.urlpaths }}
```
