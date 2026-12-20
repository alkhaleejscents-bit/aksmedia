# Creative Calendar

A private, self-hosted workspace for planning social content, reviewing images
and videos, and turning approved creative into a shared publishing calendar.

## What you can do

- Create one-use, seven-day invite links for creators and marketing managers.
- Submit image and video assets with English and Arabic captions.
- Request changes, resubmit creative, and review previous revisions.
- Approve a post with a publishing date or leave it in the approval queue
  until scheduling details are ready.
- Filter the monthly calendar by channel, campaign, and assigned publisher.
- Record publication and add a link to the live post.
- Follow submission and approval updates in the in-app inbox.

| Role | Permissions |
| --- | --- |
| Super admin | Invite teammates, submit creative, review, schedule, and mark posts published |
| Marketing manager | Submit creative, review, schedule, and mark posts published |
| Creator | Submit creative, revise their own submissions, and mark posts assigned to them published |

Signed-in members can see all posts and assets in their workspace. An invite
link grants access to whoever redeems it, so share it privately with the
intended teammate. A fresh invite for the same email invalidates the previous
link.

## Quick start

Use Python 3.11 or newer. Run the commands from the repository root.

### Windows PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:CALENDAR_SECRET = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))")
.\.venv\Scripts\python.exe -m flask --app app:create_app init-admin
.\.venv\Scripts\python.exe -m flask --app app:create_app run
```

### macOS or Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export CALENDAR_SECRET="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')"
.venv/bin/python -m flask --app app:create_app init-admin
.venv/bin/python -m flask --app app:create_app run
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) and sign in with the
admin account you created. Run `init-admin` once per workspace. Keep the same
secret across restarts to preserve sessions.

### Load demo posts

Before adding your own posts, run this command using the environment and
virtual environment above. On Windows PowerShell, use
`.\.venv\Scripts\python.exe` in place of `.venv/bin/python`.

```bash
.venv/bin/python -m flask --app app:create_app seed-demo
```

The demo creates four fictional posts. One is scheduled for today and appears
immediately on the calendar. The remaining posts show the approval states in
the queue.

## Try the team workflow

1. Sign in as the super admin, open **Team**, and create a creator invitation.
2. Redeem the link in a private window so you can keep both accounts open.
3. Submit an image or short video as the creator. Assign yourself as publisher.
4. As admin, request changes on the submission and enter a revision note.
5. As creator, open the post from the inbox, edit its caption, and resubmit.
6. As admin, approve it with a date and time. Open the calendar and select
   that month. If you approve without a proposed date, open the approval
   queue and schedule it later.
7. As the assigned creator, mark it published and optionally add its live URL.
8. In a signed-out window, open the URL of an uploaded asset. It should
   redirect to sign-in.

## Configuration

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `CALENDAR_SECRET` | Required | Random signing secret, at least 32 characters |
| `CALENDAR_TIMEZONE` | `Asia/Riyadh` | Workspace time zone used for all scheduled dates |
| `CALENDAR_DATA` | `./data` beside `app.py` | Directory for SQLite data and original uploads |
| `CALENDAR_PUBLIC_URL` | Request origin | Base address used when generating team invite links |
| `CALENDAR_HTTPS` | `0` | Set to `1` when serving the workspace over HTTPS |

Supported uploads are JPG, PNG, WebP, MP4, WebM, and MOV. Each submission
accepts up to 10 files within a 100 MiB HTTP request limit, including form
overhead. Video preview depends on browser codec support. All assets can be
downloaded by signed-in teammates.

## Host it for your team

Use a persistent data directory and serve the app with Waitress behind an
HTTPS reverse proxy. Set `CALENDAR_PUBLIC_URL` to the HTTPS address teammates
will use, enable `CALENDAR_HTTPS=1`, and keep the app server bound to loopback.

```bash
waitress-serve --listen=127.0.0.1:8000 --call app:create_app
```

Run the command from the repository root with the virtual environment
activated. Configure the proxy to allow uploads up to the application limit
and add rate limiting for sign-in and invitation requests. Back up the SQLite
database and `uploads` together. Stop the service before making a filesystem
copy if you don't use a SQLite-aware backup process.

This release supports one workspace per deployment. Invitations are shared
manually, notifications appear in the inbox, and teammates publish to social
platforms manually. Email delivery, browser push notifications, cloud object
storage, and direct social publishing are outside this release.

## License

[MIT](LICENSE)
