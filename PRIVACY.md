# Privacy policy

ContentForge is a Windows app made by **Ashwath AI**. It runs only on your own
computer. This policy explains what it does with your information, in
particular with your Google account.

The published version lives at
<https://ashwathai.online/products/contentforge/privacy/>. If the two ever
differ, the published version applies.

## What ContentForge collects

Nothing is sent to us. ContentForge has no Ashwath AI account, no server of
ours and no analytics. Everything it works with stays on your computer and in
your own Google account.

## Checking for updates

Once a day, and sooner if a whole batch of downloads fails, ContentForge asks
PyPI (<https://pypi.org>, the official Python package site) for the newest
version numbers of its two downloaders, `yt-dlp` and `gallery-dl`. If you
approve an update, it is downloaded from there. Nothing about you or your
library is sent; like any website, PyPI sees your internet address. To turn
the check off, add `"update_check": false` to `data/config.json`.

## Google sign-in and Google Sheets

Google Sheets is optional. If you connect it:

- **What it asks for:** one permission only, to see, edit, create and delete
  your Google Sheets spreadsheets (`https://www.googleapis.com/auth/spreadsheets`).
- **Why:** to read and write the spreadsheet you choose in Settings (its
  INBOX, catalogue and creator tabs). It does not open other files, your
  email, your contacts or anything else in your Google account.
- **Where the sign-in is kept:** Google gives the app a sign-in token, saved
  only on your computer in ContentForge's own folder
  (`data/google_token.json`). It is never sent to Ashwath AI or anyone else.
- **Sharing:** we do not share, sell or transfer data from your Google account
  to anyone, and we do not use it for advertising or to train AI models.
- **Limited Use:** ContentForge's use of information received from Google APIs
  follows the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
  including the Limited Use requirements.

## Removing access

You can stop ContentForge's access at any time at
<https://myaccount.google.com/permissions>. You can also delete
`data/google_token.json`, or ContentForge's whole folder, from your computer.
Because we hold no copy, there is nothing left for us to delete.

## Changes

If this policy changes, the new version is posted at the address above with a
new date.

## Contact

support@ashwathai.online
