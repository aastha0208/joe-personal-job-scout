# One-time setup: read-only Gmail access for job alerts

The finder reads LinkedIn job-alert emails with the `gmail.readonly` permission. Google enforces it: the tool can read mail but **cannot send, delete, label or change anything** (decision D017). Takes about 15 minutes, once.

## 1. Create a Google Cloud project (free)
1. Go to https://console.cloud.google.com/ and sign in with the Gmail account that gets your alerts.
2. Project menu (top left) → **New project** → name it `job-finder` → **Create**.

## 2. Turn on the Gmail API
**APIs & Services → Library** → search **Gmail API** → **Enable**.

## 3. Set up the consent screen
**APIs & Services → OAuth consent screen** (may be called **Google Auth Platform**):
- User type **External** → app name `Job finder` → your email for support and developer contact → Save.
- **Scopes / Data access:** add `.../auth/gmail.readonly` only.
- **Test users / Audience:** add your own Gmail address.
- Leave it in **Testing** mode. Only you can sign in, and nothing needs Google review.

## 4. Create the credentials file
**APIs & Services → Credentials → Create credentials → OAuth client ID**
- Application type: **Desktop app** → name `job-finder` → Create → **Download JSON**.
- Save it as `data/private/google_client_secret.json` inside the repo folder (git-ignored). It's only needed once: sign-in copies it into your system credential store, then you can delete the file.

## 5. Sign in once
```
pip install -e ".[gmail]"
joe gmail-login
```
A browser window opens. Google will say the app isn't verified; that's expected for your own Testing-mode app. Choose **Continue**, check that the only permission requested is read-only access to your email (**"View your email messages and settings"**), and allow.

The sign-in is saved in your system's credential store (Windows: Credential Manager), not in a file, so it never syncs to OneDrive or similar. Delete `data/private/google_client_secret.json` afterwards. From then on, `joe find` reads new alerts automatically.

## Notes
- **Remove access any time:** https://myaccount.google.com/permissions
- In Testing mode, Google expires the sign-in after about 7 days. When `joe find` says to, run `joe gmail-login` again.
- **No Google setup?** Set `alerts: source: file` in `data/private/finder.yaml` and drop saved alert emails (.txt or .eml) into the folder named in `path`.
