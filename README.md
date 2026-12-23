# Ticket Drop Bot

Every 12 hours this bot looks for upcoming concert and festival ticket sales and saves them in **REPORT.md**.

It checks Spotify's 100 most-listened-to artists (all genres) plus every artist on the Billboard Hot 100. Each artist is checked only once, even if they are on both lists.

## Turn it on

1. **Get a free Ticketmaster key.** Register at https://developer.ticketmaster.com. Your key is the **Consumer Key** of the app it creates for you.
2. **Save the key in this repository.** Go to **Settings > Secrets and variables > Actions > New repository secret**. Name it `TICKETMASTER_API_KEY`, paste the key, and save. Never put the key in a file: this repository is public.
3. **Run it once.** Go to **Actions > Ticket Drop Bot > Run workflow**. When it finishes, open `REPORT.md`. After that it runs by itself.

## Results

- `REPORT.md`: upcoming presales and general sales, soonest first
- `POSTS.md`: Facebook, Instagram and email drafts for the coming week's sales (nothing is posted or sent by itself)
- `data/drops.csv`: every show, for Excel or Google Sheets
- `data/drops.json`: the same data, for an app

## What it can miss

Listings come from Ticketmaster and the sites it includes (Universe and Front Gate). Shows sold only elsewhere, such as AXS, are not included.

## Change it

The country (`US`) and time zone (Los Angeles) are at the top of `bot.py`. The schedule is in `.github/workflows/ticket-bot.yml`.

## Turn it off

Go to **Actions > Ticket Drop Bot**, open the **...** menu, and choose **Disable workflow**.
