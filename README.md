# instatree

Give it one Instagram username and it builds a friendship tree: who follows whom, how strongly each pair is linked, and how deep the network goes within a crawl budget.

## Install

Install [uv](https://docs.astral.sh/uv/), then run this in the project folder:

```
uv sync
```

To try it without an Instagram account, crawl a fake network:

```
uv run instatree demo --people 139 --budget 300 --out out
```

This writes `out/graph.json` and `out/index.html`, which you can open in a browser.

## Log in

Use a spare account. The default asks for your password (and a two-factor code if you have one):

```
uv run instatree login your_spare_account
```

The password is never stored, only the session. On the first login Instagram may ask "was this you?"; approve it in the app and run the command again.

Or reuse a Firefox that is logged in to instagram.com:

```
uv run instatree login your_spare_account --firefox
uv run instatree login your_spare_account --firefox --firefox-profile PATH
```

Or use Chrome, Edge or Brave. Their saved cookies are locked to the browser on Windows, so instatree opens a window of its own with a separate profile; log in to Instagram there once. Later logins reuse that profile without showing a window if it is still logged in, and instatree closes the browser as soon as it has the cookies:

```
uv run instatree login your_spare_account --browser chrome
uv run instatree login your_spare_account --browser edge
```

Or paste the cookie: open DevTools (F12), go to Application > Cookies > `https://www.instagram.com`, copy the value of `sessionid` and paste it at the hidden prompt:

```
uv run instatree login your_spare_account --cookie
```

The `sessionid` value and the saved session give full access to the account. Never share them.

## Crawl

Start with a small budget:

```
uv run instatree crawl batch_page --budget 5 --session-user your_spare_account
```

The budget is the number of new people whose following lists are fetched. Everything fetched is saved in `instatree.db`, so running the command again continues where it stopped and does not fetch cached lists twice. If Instagram blocks you or `--max-requests` (default 300) is reached, the tree is built from what is cached. Wait a while, then run the same command again.

Other options: `--mode auto|hub|person`, `--db FILE`, `--out FOLDER`.

Press Ctrl+C to pause a scan: the tree so far is drawn, and `--resume` (or **Resume a paused scan** in the menu) carries on where it stopped. `--speed careful|faster|fastest` trades speed against the chance of being rate limited.

## Saved trees

Each scan rewrites `out/`. To keep a tree, give it a name:

```
uv run instatree crawl batch_page --budget 20 --save "college friends"
uv run instatree save "after the trip"     # keep the tree that is in out/ now
uv run instatree saved                     # list saved trees, newest first
uv run instatree saved "college friends"   # open one in the browser
```

The menu asks for a name after every scan (leave it empty to skip) and shows **Open a saved tree** once there is one. Saves are copies in `saves/`, so later scans never change them.

By default `crawl` and `export-me` use the same endpoints as the Instagram website; `--source instaloader` uses Instaloader instead.

## Live mode

After a crawl, open the tree from a local server:

```
uv run instatree serve batch_page --session-user your_spare_account
```

Then open the printed address (`http://127.0.0.1:8765/`). Selecting a person who has not been expanded shows an **Expand (following + followers)** button, which fetches their lists from Instagram and rebuilds the tree. It is paced like a crawl and can take a few minutes. `--max-requests` (default 300) caps the whole server run; restart to continue.

Profile pictures are downloaded once and cached on your computer (in the user cache folder, `instatree/pics`). The server listens on `127.0.0.1` only; keep it that way and do not expose it through a proxy or tunnel. Do not share pictures or bios without the consent of the people shown.

## Hidden followers

Instagram's follower lists are incomplete: a page with 167 followers may list only about 120. Its follower search turns up some of the missing ones. **Find hidden followers** in live mode, or `uv run instatree sweep USERNAME --session-user your_spare_account`, searches the followers for every letter, digit, `_` and `.` (38 searches or more, paced like a crawl) and adds whoever it finds. Nobody is removed, and some followers may still be missing.

## Friends can add their own lists

Private accounts can only be read by their followers. Each friend can run this on their own computer, with their own login:

```
uv run instatree login their_account
uv run instatree export-me batch_page --session-user their_account --out me.json
```

The file holds their profile and only the accounts they follow that are in the circle of `batch_page`, follow them back, or are `batch_page` itself. They send you `me.json`. Keep the files you receive in `exports/` (git ignores it), then merge and crawl again:

```
uv run instatree merge instatree.db exports/me.json
uv run instatree crawl batch_page --session-user your_spare_account
```

## What the scores mean

Each pair of accounts gets a score from 0 to 100.

- **Mutual** (both follow each other): starts at 50, dropping toward 35 as the bigger account grows from 1,000 to 5,000 followings.
- **One-way or unconfirmed**: starts from the follower-to-followed ratio of follower counts (roughly 5 to 30), and is capped at 45.
- **Circle**: up to 35 points for shared mutual friends, discounted when those friends are very popular.
- **Pickiness**: up to 15 points for accounts that follow few people.

Labels: `close`, `friends`, `acquaintance` for mutual links; `likely`, `one-sided` for one-way links; `unconfirmed` when the other side was not checked. A score is a guess from follow lists, not a fact about a friendship.

The tree is a maximum spanning tree of these scores, rooted at the seed. Groups come from Louvain community detection.

## Likely gender

Choose **Colour: Likely gender** in the viewer, or **Show** to pick out likely women, men or unknown. The toolbar shows the mix of everyone on screen, and the side panel shows the mix of a person's links.

Each guess is a probability, not a fact, and comes from the first of these that is sure enough (75% or more):

1. your correction
2. pronouns in the bio (`she/her`, `he/him`)
3. a first name in the display name, or a title or second word such as Smt, Kaur or Kumar
4. a name in the username (`riya.sharma_07`, `m.anvisha`)
5. another spelling or the ending of the display name's first word, for names the tables lack

Anything else is unknown, including pages and brands. "Vivek Sharma | Travel Creator" is read as Vivek, while "Rahul Verma Fans" and "QVX Studio" are pages. Two name tables are used, and where both know a name their shares are averaged. Two name lists fill the gaps:

- the Indian electoral rolls (naampy, CC0): women and men per first name, about 40,000 names from 475 million records
- WIPO's World Gender-Name Dictionary 2.0 (CC BY 3.0 IGO): 2.1 million names from 195 countries, which fills in names the rolls lack (many Bengali names, for example) and corrects names the rolls record noisily
- 29,000 Indian names labelled male or female (shisha-07, Apache 2.0, and faruk's Bengali names, AFL 3.0), used only for names the tables lack or can't call, and only when the name's ending doesn't point the other way. The first also lists 14,000 ordinary words, which are never guessed by their ending

On a separate list of 7,000 Indian names, the two tables together guess 88% of names (up from 68% with the rolls alone), and 88% of those guesses match the list. Some of the misses are the list's own mistakes.

Names written in Indian scripts (Bengali, Devanagari, Gurmukhi, Gujarati, Odia and the southern scripts) are spelt in Latin letters first, so "প্রদীপ্ত" is read as Pradipta. Stretched spellings ("Niirmalya", "Riyaaa") are read as the plain name. Where the electoral rolls are clear about a name, they win over the world table: Joy and Anik are men's names in India. Common first names in Arabic or Urdu script are read from a table of about 300 spellings; most other words in those scripts are left out, because their short vowels are not written.

Fancy fonts and symbols are read as plain letters: "ᴘʀɪʏᴀ", "🅼🅰🅽🅾🅹", "ᏒᎧᏂᏗᏁ", "~$hìvâm®~" and "R O H A N". Digits count as letters only where that gives a known name, so "v1shal" is Vishal.

Trees keep the guesses of the day they were built. **Open the last tree** in the menu draws it again from the cache first; from the command line:

```
uv run instatree redraw            # the last tree, from the cache, no requests
```

Correct a wrong guess with the buttons in live mode, or:

```
uv run instatree gender someone_username male      # female, male, unknown, or clear
```

## Ask an AI agent about a tree (MCP)

`instatree mcp` serves your trees to an AI agent such as Claude Code or Claude Desktop, over the Model Context Protocol. It runs on your computer. The agent can then answer questions like "who are the closest friends of @someone?", "how are these two connected?", "which friend group is mostly women?" or "who follows this account?".

Claude Code (run in this folder):

```
claude mcp add instatree -- uv run --directory /path/to/instatree instatree mcp
```

Claude Desktop, in `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "instatree": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/instatree", "instatree", "mcp"]
    }
  }
}
```

Tools:

| Tool | What it answers |
| --- | --- |
| `list_trees` | the last tree, saved trees, accounts in the cache |
| `tree_overview` | size, link kinds, friend groups, connector, gender mix, best connected |
| `find_people` | search by part of a username or name |
| `person` | one person's profile, likely gender, group and strongest links |
| `friends` | someone's links, strongest first, filtered by strength or likely gender |
| `mutual_friends` | who two people both know, and their own link |
| `connection_path` | how two people are connected, through the strongest links |
| `group_members` | who is in a friend group |
| `gender_mix` | likely women, men and unknown, in a tree, a group or someone's links |
| `top_people` | most connected, most strongly connected, most followed |
| `fetch_profile` | a profile, from the cache or Instagram (one request) |
| `fetch_following` / `fetch_followers` | someone's lists, from the cache or Instagram |

Every tool takes a tree: a saved tree's name, a cached account (drawn from the cache on the spot), or nothing for the last tree built. Usernames work with or without `@`, in any case; a name that is not exact gets suggestions.

The analysis tools read only files on your computer. The fetch tools use your saved login, are paced like a careful crawl, and stop after `max_requests` requests (20 unless the agent asks for more, at most 100); a long list is saved as it is read, and the next call continues it. Start the server with `--offline` to never read Instagram, and `--session-user` to pick a login. What the agent reads goes to the agent's model provider, like anything else you show it.

## Safety

- Instagram may flag, limit or ban accounts that automate requests. Use a spare account, at your own risk.
- Requests are paced 3 to 6 seconds apart.
- `--max-requests` caps one run. Keep it low.

## Privacy

- Everything stays on your computer. Nothing is uploaded.
- Get consent from the people shown before you share a page or an export.
- Never commit session files, `*.db`, `out/`, export files or raw captures.
- Gender guesses are for counting and colouring. Don't use them to decide anything about a person.
