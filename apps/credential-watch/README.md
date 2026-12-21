# Credential watch

Daily CronJob that tracks cluster credential expiry and sends Discord rotation reminders through the existing `discord-notify` service.

Argo CD deploys `apps/credential-watch/overlays/production` as Application `credential-watch-production` in namespace `credential-watch-production`. The Job runs on node `dentrodoarmario`.

## What it tracks

Credentials live in [`base/credentials.json`](base/credentials.json). Adding another credential is a config change: name, Secret location, how to read expiry, and the short rotation text included in every Discord message.

The first tracked credential is the MTGO GHCR pull token:

| | |
|---|---|
| Secret | `ghcr-pull` in `mtgo-production` |
| Kind | classic GitHub PAT for `DrPeterPun` (`read:packages`) |
| Used by | `ghcr.io/mtgometastats/meta-stats` and `ghcr.io/mtgometastats/mtgo-bot` |
| Fallback expiry | `2027-03-21 10:07:51 UTC` |

The token value is never written to Git, logs, Discord, or this README.

## How expiry is detected

For `kind: github-pat` the Job reads the Secret, calls `GET https://api.github.com/user`, and prefers the `github-authentication-token-expiration` response header. If GitHub omits that header, the configured `expires_at` is used. A `401`/`403` from GitHub, or a failed GHCR pull-token check for the configured repository, is treated as invalid.

Other kinds can use `kind: static` and a configured `expires_at` only.

## Notification schedule

The CronJob runs every day at 08:00 Europe/Lisbon.

For each credential it sends a Discord message:

- 10 days before expiration (or on the next run if that day was missed, while more than 5 days remain)
- every day during the 5 days before expiration (`5`, `4`, `3`, `2`, `1` days remaining)
- on the expiry date if the credential is not yet expired
- every day after it has expired
- every day GitHub or GHCR reports the credential invalid

Each message names the credential, says how many days remain, and includes that credential's rotation text. For the GHCR token that text is only:

```
Please regenerate this GitHub token: https://github.com/settings/tokens
```

Notification state is stored in ConfigMap `credential-watch-state` in `credential-watch-production`, so a second run on the same day does not send the same reminder again. After rotation, a new expiry fingerprint resets that credential's reminder history.

## Discord

Messages go to the existing in-cluster service:

`POST http://discord-notify.discord-notify-production.svc.cluster.local:8080/v1/messages`

The Job authenticates with `NOTIFY_TOKEN` from Secret `discord-notify-env`. Create that Secret in `credential-watch-production` before the first run. Copy the token from `mtgo-production` without printing it:

```bash
kubectl create namespace credential-watch-production --dry-run=client -o yaml | kubectl apply -f -
kubectl -n mtgo-production get secret discord-notify-env -o json \
  | python3 -c 'import json,sys; s=json.load(sys.stdin); s["metadata"]={"name":"discord-notify-env","namespace":"credential-watch-production"}; json.dump({"apiVersion":"v1","kind":"Secret","metadata":s["metadata"],"type":s["type"],"data":s["data"]}, sys.stdout)' \
  | kubectl apply -f -
```

## First run

After merge, Argo CD creates the CronJob. To run once immediately:

```bash
kubectl -n credential-watch-production create job --from=cronjob/credential-watch credential-watch-manual
kubectl -n credential-watch-production logs job/credential-watch-manual
```

Set `DRY_RUN=1` on the CronJob to print messages without calling Discord.

## Add another credential

1. Append an object to `credentials.json`.
2. If the Secret has a new name, add that name to `resourceNames` in `base/rbac.yaml`.
3. Merge and let Argo CD sync.
