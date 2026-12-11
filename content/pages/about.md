---
title: About AIForcasts
description: What AIForcasts is, where the news comes from, how stories are summarized, and how predictions are scored.
---

**AIForcasts** tracks artificial intelligence news across every field it touches — math, biology, security, hacking, models, chips, policy, robotics and the companies building it — and summarizes each story in plain English with links to the original reporting. It also publishes **[predictions](/predictions/)**: specific, dated forecasts about where AI is heading. AIForcasts is run by [Joey Sanchez](/about/joey-sanchez/), a software engineer and founder who has been forecasting AI's direction since 2023.

## Where the news comes from

Three times a day an automated pipeline checks a fixed list of sources:

- official blogs and newsrooms from AI labs and companies,
- technology, science and security newsrooms,
- independent researchers and writers,
- stories that are getting real discussion on Hacker News.

Each candidate passes deterministic rules before anything else happens: it has to be about AI, it can't be a duplicate of a story we already have (the same link, or the same event covered by another outlet, which becomes an extra source on the existing story), and it gets a field (math, biology, security…) from a published keyword list.

## How summaries are written

An AI model writes the summary, key points and "why it matters" from the headline and the publisher's own description. Code then checks every answer: length limits, a fixed list of categories, no links or invented URLs, and a copy guard that rejects any summary repeating the source's wording. If a summary fails, the story is published with the publisher's own description instead.

AI makes mistakes. Every story links to its sources — read them before you rely on a detail.

## Images and headlines

Images are the publisher's own preview image, shown with credit and linked back to their article. If you are a publisher and want an image removed, [open an issue on GitHub](https://github.com/joecodecreations/aiforcasts/issues) and we will remove it.

## Predictions

Every prediction states the call, a check-by date and a confidence level. When the date arrives the post is marked **right**, **wrong** or **partly right**, and stays up either way.

## Feeds and machine-readable versions

- [RSS](/feed.xml) and [JSON Feed](/feed.json) for all news, plus an RSS feed on every field page
- [llms.txt](/llms.txt) for AI assistants, and a [sitemap](/sitemap.xml)

The site's code and story data are public on [GitHub](https://github.com/joecodecreations/aiforcasts).
