# Setup

ContentForge runs on one Windows PC. The library, downloads and catalogue work
on their own; Google Sheets (control from your phone) and the Chrome extension
are optional and can be added later.

Allow about 30 minutes for everything. Each part ends with a check so you know
it worked before moving on. If something goes wrong, the message you see is in
[`troubleshooting.md`](troubleshooting.md).

> **Rights first.** Only download content you are allowed to keep. A public post
> is not a licence, and Instagram's terms restrict automated access. ContentForge
> only reaches content your own signed-in account can already see; it does not
> and will not get around logins, private accounts, paywalls or other access
> controls. See [Rights and legal](#rights-and-legal).

## 1. Install

You need **Windows 10 or 11**, **Python 3.11 or newer** (from python.org, with
"Add python.exe to PATH" ticked; 3.14 is what CI tests) and **Google Chrome**.

1. Download or clone this repository, for example to `C:\Users\<you>\ContentForge`.
2. Double-click **`setup_windows.bat`**. It creates a private Python environment
   in `.venv`, installs the requirements and the Playwright browser driver, and
   creates the `data`, `downloads` and `logs` folders. It takes a few minutes.
3. Double-click **`run_contentforge.bat`**. A minimised "ContentForge Worker"
   window and a browser tab at `http://localhost:8501` open.

**Check:** the Overview page shows the System panel with **WORKER: ONLINE**,
and a note that Google Sheets is not set up yet. That note is expected.

The UI only listens on this PC (`localhost`). Other devices on your network
cannot open it.

## 2. Add your first content

1. Open **Add content**.
2. Paste a YouTube channel, playlist or video link under **YouTube**, choose how
   many items to catalogue, and press **Discover YouTube content**.
3. The Tasks table below shows the discovery; the background worker runs it.
4. Open **Library** to see the items, and **Downloads** to download them.

**Check:** the task reaches **Done**, and the items appear in the Library.

You can close the browser tab at any time. Downloads carry on in the worker.

## 3. Start the worker automatically (recommended)

So that remote commands work without opening ContentForge, register the
worker to start when you sign in to Windows. In the project folder, open
PowerShell and run:

```
powershell -ExecutionPolicy Bypass -File .\install_scheduled_task.ps1
```

**Check:** it prints `Registered 'ContentForge Worker'`. After your next
sign-in, Overview shows **WORKER: ONLINE** without starting anything.

To remove it: the same command with `-Uninstall`. Details in
[`operations.md`](operations.md#starting-automatically-at-logon).

## 4. Google Sheets: control from your phone (optional)

The spreadsheet gives you an **INBOX** you can edit from the Google Sheets app
on your phone, and a mirror of your catalogue (`ALL CONTENT` plus one tab per
creator). Your PC still does all the work; SQLite on the PC stays the source
of truth.

### 4.1 Create a Google Cloud OAuth client (once)

1. Go to <https://console.cloud.google.com/> and sign in with the Google account
   that will own the spreadsheet.
2. Create a project (any name, for example "ContentForge").
3. **APIs & Services → Library**: search for **Google Sheets API** and press **Enable**.
4. **APIs & Services → OAuth consent screen**: choose **External**, fill in an
   app name and your email, and under **Test users** add your own Google
   address.

   **Then publish it, or you will sign in again every week.** While the app's
   publishing status is **Testing**, Google lets a sign-in last only 7 days.
   Under **Audience** (older consoles: **OAuth consent screen**) press
   **Publish app** to move it to **In production**. You do not need Google's
   verification for your own use. Leave the **App logo** empty, because a logo
   sends the app to Google for review. If the Branding page insists on a home
   page and privacy policy link, use pages you control (for example the
   `PRIVACY.md` of your own copy of this project on GitHub) and list their
   domain under **Authorised domains**. Staying in Testing also works: when the
   week is up, ContentForge says "Google is disconnected" and you press
   **Connect Google account** again.
5. **APIs & Services → Credentials → Create credentials → OAuth client ID**,
   application type **Desktop app**. Press **Download JSON**.
6. Save the downloaded file as **`data\google_oauth_client.json`** in the project
   folder. Do not leave it anywhere else in the project: it contains a secret.

### 4.2 Create the spreadsheet

1. Create a new, empty Google Sheet with the same Google account.
2. Copy its address from the browser, for example
   `https://docs.google.com/spreadsheets/d/1AbC…xyz/edit`.
3. In ContentForge, open **Settings**, paste the address into
   **SPREADSHEET LINK OR ID** and press **Save spreadsheet**.

It is saved in `data\config.json` on this PC only (or set the environment
variable `CONTENTFORGE_SPREADSHEET_ID`). The checklist on Settings now shows
**✅ Spreadsheet**.

### 4.3 Sign in

1. In **Settings**, press **Connect Google account**.
2. A Google sign-in page opens. Choose your account. Because the app is not
   verified, Google shows "Google hasn't verified this app": press
   **Advanced → Go to … (unsafe)** or **Continue**. Allow access to Google Sheets.
3. The browser says the authentication flow has completed. Close it.

**Check:** the checklist shows three ✅. Within a minute the worker creates the
`INBOX` and `ALL CONTENT` tabs in your sheet. The token is kept in
`data\google_token.json` and refreshed automatically; if Google ever revokes
it, ContentForge asks you to sign in again.

### 4.4 The INBOX

| Column | What it is |
|---|---|
| A `Source URL` | Paste a link here |
| C `Command` | `DISCOVER`, `DOWNLOAD`, `CANCEL`, `RETRY`, `DELETE` or `FORCE DOWNLOAD` |
| D `Status`, E `Result`, F `Content IDs` | Filled in by ContentForge |
| G `Submitted At`, H `Updated At` | Times |
| I `Task ID` | Filled in by ContentForge. Do not edit it. Clear it to re-issue a row as new. |
| K–N | Settings (**Batch Size**) and control (**Global Command**: `RUN`, `PAUSE`, `STOP`; **Worker Status**) |
| O | Short help |

**First DISCOVER from your phone:**

1. Paste a link into column A of a new row.
2. Set column C to **DISCOVER**.
3. Within about 15 seconds `Status` becomes `QUEUED`, then `DISCOVERING`, then
   **`IMPORTED`**, with the found items' IDs in `Content IDs`.
4. Set column C to **DOWNLOAD**. `Status` moves to `DOWNLOADING`, then
   `DOWNLOADED` (or `FAILED` with the reason in `Result`).

`CANCEL` stops that row between files. `RETRY` requeues only its failed items.
Several rows can run at once; each gets only its own result, even if you sort
or reorder the sheet meanwhile. Large downloads go in batches of **Batch Size**.

## 5. Instagram

Instagram works two ways. Both use only what your own account can see.

### 5.1 Automatic: profile DISCOVER through the dedicated Chrome

A profile link (`https://www.instagram.com/<name>/`) with **DISCOVER** is
scanned in a separate Chrome window with its own profile
(`data\instagram_browser_profile`, debugging port 9222), never your everyday
Chrome.

1. The first profile DISCOVER opens that window. **Sign in to Instagram in it
   once.** If the first scan failed because you were signed out, set the row to
   DISCOVER again.
2. Each scan brings in up to **Batch Size** new links; DISCOVER again for the
   next batch.
3. The window closes by itself a minute after the last scan. Closing it
   yourself is safe.

### 5.2 Manual: the Chrome extension

For collecting from a page you are already looking at in your normal Chrome.

1. Open `chrome://extensions`, enable **Developer mode**, press **Load unpacked**
   and choose the **`chrome_extension`** folder. Pin **ContentForge Instagram
   Collector**.
2. In ContentForge, open **Add content → Bridge token for the extension** and
   copy the token.
3. Click the extension, open **Bridge token**, paste it and press **Save token**.
4. Open an Instagram profile, scroll until the grid has loaded, click the
   extension and press **Collect visible Instagram links**.
5. In ContentForge, **Add content → Import Chrome links**.

**Check:** the extension reports "Collected N links", and the import adds them
to the Library.

The extension also hands your Instagram session cookies to ContentForge
(`data\instagram_session_cookies.txt`) so downloads use the same session.
Treat that file like a password. Only ContentForge's own extension, holding the
token, can write it.

## 6. Where things live

```
data\contentforge.db              the catalogue and the task queue (back this up)
data\config.json                  spreadsheet ID and bridge token
data\google_*.json                your OAuth client and Google token (credentials)
data\instagram_*                  Instagram session and the dedicated Chrome profile (credentials)
downloads\<Platform>\<Creator>\   your media
logs\worker.log                   what the worker did
```

None of it is ever committed to Git. See [`../SECURITY.md`](../SECURITY.md).

## Rights and legal

- Download and reuse only what you are authorised to. Downloading a public post
  does not give you the right to republish it.
- ContentForge uses your own signed-in session and only reaches content that
  session can already see. It does not bypass logins, private accounts,
  paywalls, rate limits or any other access control, and it will not be
  extended to do so.
- Instagram's and YouTube's terms of service restrict automated access. You are
  responsible for complying with them and with copyright law where you live.
