"""Seeded, deterministic synthetic data for the router.

Each clause comes from a per-intent template written in a tiny grammar: "(a|b|)" picks one alternative (empty
allowed, nesting allowed), "{app}" is a slot filled from an entity pool, "<loc>" is a macro. Clauses get politeness
wrappers ("could you please", "go ahead and"), disfluencies ("um", "like", "open sa- open safari", duplicated or
dropped words), ASR or Whisper styling (no punctuation and number words vs. commas, digits and capitals), and are
chained 1-6 deep with joiners ("then", "and after that", "once that's done", ",").

Generalization split ("gen"): templates marked with a leading "!" and the entity values in each pool's `held` list
never appear in train/dev; the gen split uses held entities everywhere and held templates half the time.
"""

from __future__ import annotations

import random
import re
import zlib
from dataclasses import dataclass

from voxos.nlu.base import INTENTS
from voxos.nlu.labels import Example, assemble

# ======================================================================================= entity pools ============


@dataclass(frozen=True)
class Pool:
    train: tuple
    held: tuple = ()

    def pick(self, rng: random.Random, held: bool):
        src = self.held if (held and self.held) else self.train
        return rng.choice(src)


APPS = Pool(
    train=(
        ("Terminal", ("terminal",)), ("Safari", ("safari",)), ("Google Chrome", ("chrome", "google chrome")),
        ("Notes", ("notes", "apple notes")), ("Finder", ("finder",)), ("Music", ("music", "apple music")),
        ("Spotify", ("spotify",)), ("Mail", ("mail", "apple mail")), ("Messages", ("messages", "imessage")),
        ("Visual Studio Code", ("visual studio code", "vs code", "vscode")), ("Slack", ("slack",)),
        ("Calendar", ("calendar",)), ("System Settings", ("system settings", "settings", "system preferences")),
        ("Claude", ("claude", "claude desktop")), ("Zoom", ("zoom",)), ("Discord", ("discord",)),
        ("Xcode", ("xcode",)), ("Notion", ("notion",)), ("Photos", ("photos",)), ("Preview", ("preview",)),
        ("Pages", ("pages",)), ("Numbers", ("numbers",)), ("App Store", ("app store", "the app store")),
        ("FaceTime", ("facetime",)), ("Reminders", ("reminders",)), ("Maps", ("maps", "apple maps")),
        ("Firefox", ("firefox",)), ("Arc", ("arc", "arc browser")), ("iTerm", ("iterm", "iterm2")),
        ("Cursor", ("cursor",)), ("Docker", ("docker", "docker desktop")), ("Postman", ("postman",)),
        ("Microsoft Word", ("word", "microsoft word")), ("Microsoft Excel", ("excel", "microsoft excel")),
        ("PowerPoint", ("powerpoint",)), ("WhatsApp", ("whatsapp",)), ("Signal", ("signal",)),
        ("Linear", ("linear",)), ("Steam", ("steam",)), ("OBS", ("obs",)), ("Logic Pro", ("logic pro", "logic")),
        ("GarageBand", ("garageband",)), ("TextEdit", ("textedit", "text edit")), ("Calculator", ("calculator",)),
        ("Weather", ("weather app",)), ("Podcasts", ("podcasts",)), ("TV", ("apple tv", "the tv app")),
        ("Books", ("books",)), ("Contacts", ("contacts",)), ("Shortcuts", ("shortcuts",)), ("Console", ("console",)),
        ("Microsoft Teams", ("teams", "microsoft teams")), ("Outlook", ("outlook",)), ("Simulator", ("simulator",)),
        ("Blender", ("blender",)), ("VLC", ("vlc",)), ("Sublime Text", ("sublime", "sublime text")),
        ("Android Studio", ("android studio",)), ("TablePlus", ("tableplus",)), ("Keynote", ("keynote",)),
        ("1Password", ("1password", "one password")), ("Activity Monitor", ("activity monitor",)),
    ),
    held=(
        ("Obsidian", ("obsidian",)), ("Figma", ("figma",)), ("Warp", ("warp",)), ("Final Cut Pro", ("final cut pro",
                                                                                                   "final cut")),
        ("Telegram", ("telegram",)), ("Brave", ("brave", "brave browser")), ("Disk Utility", ("disk utility",)),
        ("PyCharm", ("pycharm",)), ("Audacity", ("audacity",)), ("Raycast", ("raycast",)), ("Spark", ("spark",)),
        ("Things", ("things",)), ("Bear", ("bear",)), ("Zed", ("zed",)), ("Ghostty", ("ghostty",)),
        ("Microsoft Edge", ("edge", "microsoft edge")),
    ),
)

DOMAINS = Pool(
    train=("google.com", "github.com", "youtube.com", "news.ycombinator.com", "reddit.com", "twitter.com", "x.com",
           "amazon.com", "wikipedia.org", "en.wikipedia.org", "docs.python.org", "stackoverflow.com", "gmail.com",
           "mail.google.com", "nytimes.com", "espn.com", "netflix.com", "linkedin.com", "apple.com",
           "developer.apple.com", "anthropic.com", "claude.ai", "openai.com", "vercel.com", "notion.so",
           "figma.com", "localhost:3000", "localhost:8080", "localhost:5173", "arxiv.org", "huggingface.co",
           "pypi.org", "npmjs.com", "docs.anthropic.com", "cnn.com", "bbc.co.uk", "weather.com", "maps.google.com",
           "drive.google.com", "calendar.google.com", "twitch.tv", "spotify.com", "medium.com", "substack.com",
           "ycombinator.com", "producthunt.com", "stripe.com", "aws.amazon.com", "chat.openai.com",
           "opengrid.dev", "nba.com", "target.com", "bestbuy.com", "coinbase.com"),
    held=("imdb.com", "etsy.com", "craigslist.org", "theverge.com", "techcrunch.com", "discord.com", "zillow.com",
          "airbnb.com", "ebay.com", "duckduckgo.com", "kaggle.com", "gitlab.com", "localhost:8000"),
)
URL_PATHS = ("/anthropics", "/anthropics/claude-code", "/settings", "/trending", "/pulls", "/r/macapps", "/docs",
             "/login", "/pricing", "/blog", "/about", "/search", "/inbox", "/new", "/issues", "/notifications")

PRODUCTS = Pool(("b200", "h100", "a100", "rtx 5090", "rtx 4090", "m4 macbook pro", "iphone 17", "airpods pro", "ps5",
                 "steam deck", "tesla model y", "kindle", "apple watch", "standing desk", "mechanical keyboard",
                 "noise cancelling headphones", "mac mini", "ipad air", "pixel 10", "gpu", "4k monitor",
                 "espresso machine", "electric bike", "gh200", "mi300x"),
                ("framework laptop", "quest 3", "oura ring", "dyson vacuum", "rtx 5080", "b300"))
TASKS = Pool(("center a div", "reverse a linked list", "make sourdough bread", "tie a tie", "fix a leaky faucet",
              "change a tire", "write a cover letter", "use git rebase", "install homebrew", "boil an egg",
              "train a neural network", "set up ssh keys", "clear the browser cache", "unclog a drain",
              "make cold brew", "parallel park", "deploy to vercel", "undo a git commit", "split a pdf"),
             ("knit a scarf", "jump start a car", "fold a fitted sheet", "grow tomatoes"))
CITIES = Pool(("chicago", "new york", "san francisco", "london", "tokyo", "paris", "austin", "seattle", "boston",
               "berlin", "denver", "miami", "los angeles", "toronto", "cairo", "dubai", "mexico city", "rome"),
              ("lisbon", "nairobi", "osaka", "montreal", "sydney", "seoul"))
FOODS = Pool(("ramen", "pizza", "tacos", "sushi", "thai food", "coffee", "brunch", "bagels", "burgers", "pho",
              "indian food", "bbq", "dumplings", "ice cream", "shawarma"),
             ("dim sum", "falafel", "ethiopian food", "poke"))
CONCEPTS = Pool(("transformers", "quantum computing", "kubernetes", "rust lifetimes", "the krebs cycle", "inflation",
                 "mlx", "the attention mechanism", "black holes", "compound interest", "react hooks",
                 "docker volumes", "the french revolution", "photosynthesis", "crispr", "bitcoin halving",
                 "mixture of experts", "diffusion models", "tcp handshakes"),
                ("lambda calculus", "plate tectonics", "zero knowledge proofs", "kalman filters"))
TEAMS = Pool(("lakers", "bulls", "yankees", "warriors", "cubs", "patriots", "arsenal", "real madrid", "knicks"),
             ("celtics", "liverpool", "dodgers"))
COMPANIES = Pool(("nvidia", "apple", "tesla", "microsoft", "google", "amazon", "meta", "anthropic"),
                 ("amd", "intel", "coreweave"))
COUNTRIES = Pool(("canada", "japan", "egypt", "brazil", "germany", "india", "mexico"), ("kenya", "norway"))

QUERY_PATTERNS = Pool(
    train=("{product} prices", "{product} price", "{product} reviews", "best {product}", "{product} vs {product}",
           "cheap {product}", "{product} benchmarks", "{product} rental prices", "where to buy {product}",
           "{product} release date", "how to {task}", "how do i {task}", "easy way to {task}",
           "weather in {city}", "best {food} in {city}", "{food} near me", "flights to {city}",
           "cheap flights to {city}", "hotels in {city}", "time in {city}", "what is {concept}",
           "{concept} explained", "{concept} tutorial", "{concept} for beginners", "intro to {concept}",
           "{team} score", "who won the {team} game", "{team} schedule", "{food} recipe", "recipe for {food}",
           "{company} stock price", "news about {company}", "population of {country}", "capital of {country}",
           "salt and pepper shrimp recipe", "chicken and rice recipe", "mac and cheese recipe", "lofi beats",
           "mlx transformer examples", "python list comprehension", "regex for email addresses"),
    held=("{product} deals", "things to do in {city}", "how does {concept} work", "history of {concept}",
          "{company} earnings", "is {food} healthy"),
)

QUERY_TIME = ("next weekend", "this weekend", "tonight", "tomorrow", "in march", "this week", "today", "2026",
              "near me", "right now", "for beginners", "on reddit")

FILE_QUERIES = Pool(
    ("resume", "tax return", "budget spreadsheet", "q3 report", "invoice from march", "lease agreement",
     "passport scan", "pitch deck", "meeting notes from monday", "wedding photos", "project proposal", "thesis draft",
     "cover letter", "w2", "bank statement", "budget.xlsx", "notes.txt", "main.py", "report.pdf", "invoice.pdf",
     "resume.pdf", "index.html", "package.json", "readme.md", "config.yaml", "todo.txt", "photo.jpg", "dockerfile",
     "slides from last week", "contract", "receipts", "boarding pass", "lab report", "design doc"),
    ("insurance card", "offer letter", "schema.sql", "app.tsx", "birth certificate", "roadmap"),
)

TEXTS = Pool(
    ("hello world", "sounds good see you then", "on my way", "running five minutes late",
     "i'll be there in ten minutes", "let's meet at three", "can we push this to tomorrow", "lgtm", "lgtm ship it",
     "thanks for the update", "happy birthday", "be right back", "sorry i missed your call",
     "what time works for you", "let me check and get back to you", "i'll call you later", "see you tomorrow",
     "good morning team", "the meeting is moved to four", "please review my pr when you get a chance",
     "dear hiring manager", "best regards", "print hello world", "fix typo in readme", "milk eggs and bread",
     "i'm on it", "got it thanks", "no worries", "sure thing", "pick up the kids at five then go to the store",
     "first this and then that", "we can do it tomorrow and then ship friday", "hey {name}", "thanks {name}",
     "hi {name} how are you", "{name} can you send me the deck", "love you", "count me in", "my bad",
     "i will look into it", "yes that works for me", "can't make it today", "great job everyone",
     "the build is green", "running late be there soon", "call me when you can", "almost done",
     "hey sorry running five minutes late"),
    ("okay talk soon", "{name} the doc is ready", "i'll send it over tonight", "let's circle back next week"),
)
NAMES = Pool(("john", "sarah", "mike", "alex", "priya", "omar", "emma", "david", "lisa", "chris", "maria", "sam"),
             ("fatima", "kenji", "sofia", "noah"))

COMMANDS = Pool(
    ("git status", "git pull", "git push", "git log", "git diff", "npm install", "npm run dev", "npm test",
     "npm run build", "yarn dev", "pnpm install", "ls", "ls -la", "pwd", "make", "make test", "make build",
     "cargo build", "cargo test", "cargo run", "python3 main.py", "python manage.py migrate", "pytest",
     "pip install requests", "brew update", "brew upgrade", "docker ps", "docker compose up", "kubectl get pods",
     "top", "htop", "df -h", "whoami", "uptime", "node index.js", "go test ./...", "swift build", "terraform plan",
     "./run.sh", "bun install", "uv sync", "ruff check .", "tsc --noEmit", "ping google.com",
     "curl localhost:3000", "cat readme.md", "open .", "code .", "echo hello world", "git checkout main",
     "git fetch", "npm start", "python -m pytest", "docker build .", "brew install wget"),
    ("git stash", "rake db:migrate", "gradle build", "flutter run", "ollama list", "deno task dev",
     "poetry install", "ssh devbox", "git rebase main", "yarn test"),
)

PROMPT_VERBS = Pool(("fix", "refactor", "add tests for", "write tests for", "document", "review", "clean up",
                     "speed up", "debug", "update", "add logging to", "add type hints to", "rewrite", "simplify",
                     "explain"), ("optimize", "port", "harden"))
PROMPT_THINGS = Pool(("the failing tests", "the readme", "the login flow", "the parser", "the api client",
                      "the build script", "the ci pipeline", "the database schema", "the settings page", "the router",
                      "the auth middleware", "the docs", "the last commit", "the onboarding flow", "the cli",
                      "the payment code", "the search page"),
                     ("the checkout page", "the websocket server", "the cache layer"))
PROMPT_FIXED = Pool(("add dark mode", "add rate limiting to the endpoints", "bump the version", "find the memory leak",
                     "set up github actions", "migrate to python 3.12", "add a dockerfile", "write a changelog",
                     "make the tests pass", "figure out why ci is red", "fix the failing tests",
                     "update the readme", "add a health check endpoint", "write tests for the router"),
                    ("add i18n support", "split the monolith into services"))

PATHS = Pool(("opengrid", "voxos", "api", "website", "dotfiles", "backend", "frontend", "infra", "blog", "monorepo",
              "my-app", "scripts", "desktop", "downloads", "documents", "~/code/opengrid", "~/projects/api",
              "~/desktop/voxos", "~/dev/website", "src", "~/code/api", "opengrid-terminal", "server", "mobile app"),
             ("homelab", "portfolio", "~/work/billing", "ml-experiments", "landing-page"))

TITLES = Pool(("groceries", "meeting notes", "ideas", "todo", "to do list", "standup", "book list", "gift ideas",
               "shopping list", "packing list", "workout plan", "recipes", "project ideas", "questions for the doctor",
               "weekend plans", "budget", "reading list", "movie list", "trip planning", "interview notes"),
              ("wedding plans", "garden", "interview prep", "side projects"))
NOTE_TEXTS = Pool(("buy milk and eggs", "call the dentist tomorrow", "pick up dry cleaning",
                   "finish the slides and email bob", "renew passport", "call mom on sunday",
                   "book flights for thanksgiving", "pay rent", "water the plants", "the wifi password is on the router",
                   "ask about the deadline", "try the new ramen place", "cancel the gym membership",
                   "follow up with the recruiter", "milk eggs and bread", "email sarah about the launch",
                   "fix the bike tire", "order more coffee", "review the contract then sign it"),
                  ("schedule the vet appointment", "back up the laptop", "return the library books"))
TARGETS = Pool(("submit", "sign in", "log in", "send", "ok", "next", "continue", "save", "download", "reply",
                "accept all cookies", "allow", "deny", "sign up", "add to cart", "checkout", "back", "share", "upload",
                "search", "new message", "compose", "merge pull request", "approve", "edit", "cancel", "done", "got it",
                "learn more", "skip", "start free trial", "close", "settings", "install", "update now", "open",
                "yes", "no thanks", "accept", "remind me later"),
               ("dismiss", "retry", "request access", "join meeting", "export"))
PERSONS = Pool(("sarah", "john", "my boss", "the team", "mom", "dad", "alex", "my landlord", "the recruiter", "priya"),
               ("kenji", "my manager", "the client"))
CTOPICS = Pool(("the quarterly report", "the outage", "the launch", "friday's meeting", "the budget", "the offsite"),
               ("the hiring plan", "the migration"))

# Open-vocabulary material: random phrases and pseudo app names teach the model to find slot spans from context
# (and char n-grams) instead of memorizing the entity lists.
COMMON_WORDS = tuple("""
time year people way day man thing woman life child world school state family student group country problem hand
part place case week company system program question work government number night point home water room mother area
money story fact month lot right study book eye job word business issue side kind head house service friend father
power hour game line end member law car city community name president team minute idea kid body information back
parent face others level office door health person art war history party result change morning reason research girl
guy moment air teacher force education foot boy age policy music market sense nation plan college interest death
experience effect class control care field development role effort rate heart drug show leader light voice wife
police mind price report decision son view relationship town road arm difference value building action model season
society tax director position player record paper space ground form event official matter center couple site project
activity star table need court oil situation cost industry figure street image phone data picture practice piece
land product doctor wall patient worker news test movie north love support technology step baby computer type
attention film tree source organization hair window evidence population truth song letter garden blue green red
orange purple yellow quick bright happy small large final early late open simple fresh golden silver quiet modern
river mountain ocean cloud forest stone paper glass metal coffee pizza tiger falcon rocket pixel nova echo atlas
summit harbor maple cedar willow velvet copper crystal thunder ember lunar solar alpha delta omega vector matrix
""".split())
SYLLABLES = ("ka", "lo", "mi", "zen", "tra", "vo", "fy", "ly", "qu", "rix", "on", "ex", "io", "pa", "dro", "na",
             "sto", "ble", "ar", "ko", "nu", "vi", "sa", "tek", "ma", "ra", "ze", "po", "li", "fu")


KEY_MODS = ("command", "cmd", "control", "ctrl", "option", "alt", "shift")
KEY_KEYS = tuple("tnwcvzaqsrfplkbxm") + ("1", "2", "3", "4", "5", "one", "two", "three", "four", "five", "tab",
                                        "space", "return", "enter", "delete", "left", "right", "up", "down")
KEY_SINGLE = ("enter", "return", "escape", "esc", "tab", "space", "delete", "backspace", "the down arrow",
              "the up arrow", "left arrow", "right arrow", "page down", "page up", "f5", "home", "end")
KEY_COMMON = ("command t", "command w", "command shift four", "cmd shift 4", "command c", "command v", "command z",
              "command q", "command tab", "control c", "command space", "command shift t", "option tab",
              "cmd+t", "cmd+shift+4", "ctrl+c", "command n", "command s", "command f", "command r",
              "command plus t", "command option escape", "command shift 3")


def _num_words(n: int, rng: random.Random) -> str:
    ones = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
            "seventeen eighteen nineteen").split()
    tens = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
    if n < 20:
        return ones[n]
    if n == 100:
        return rng.choice(("a hundred", "one hundred", "hundred"))
    t, o = divmod(n, 10)
    return tens[t] if o == 0 else tens[t] + rng.choice((" ", " ", "-")) + ones[o]


# ======================================================================================== templates ==============

MACROS = {
    "<loc>": "(|in {path}|in the {path} (folder|directory|repo|project)|in my {path} (folder|repo|project|)|"
             "for {path}|for the {path} (repo|project)|inside {path}|in the {path} (folder|repo))",
    "<locreq>": "(in {path}|in the {path} (folder|directory|repo|project)|in my {path} (folder|repo|project|)|"
                "for the {path} (repo|project)|inside {path})",
    "<pr>": "(|and (ask|tell) it to {prompt}|and have it {prompt}|to {prompt}|with the prompt {prompt}|"
            "and get it to {prompt}|so it can {prompt})",
    "<vol>": "(the volume|the sound|the audio|volume|the music|it|this|that)",
    "<song>": "(song|track|tune|one)",
}

T: dict[str, list[str]] = {
    "open_app": [
        "(open|launch|start|fire up|open up|pull up|boot up|load up) {app}",
        "(open|launch|start) (up |)(the|my) {app} (app|application|)",
        "(open|launch) {app} (for me|real quick|please|now|)",
        "(i need|i want|give me) {app} (open|)",
        "(start up|spin up|get) {app} (going|running|started|up)",
        "!(could|can) you (get|have) {app} (open|opened|launched|up)",
        "!(bring|pull) {app} up (for me|)",
        "!get me into {app}",
    ],
    "quit_app": [
        "(quit|close|exit|kill|shut down|force quit) (the |){app} (app|)",
        "(close|quit) (out |)of {app}",
        "(get rid of|shut|turn off) {app}",
        "(quit|close|kill) {app} (now|for me|please|right now|)",
        "!(make|have) {app} (quit|close)",
        "!(i'm|we're) done with {app} (close it|quit it|shut it down)",
        "!(end|terminate) {app}",
    ],
    "switch_app": [
        "(switch|swap|change|flip) (over |back |)to {app}",
        "(go|jump|head|go back|hop) (over |)to {app}",
        "(bring up|show me|focus|focus on|bring forward) {app}",
        "(bring|put) {app} (to the front|in front|forward)",
        "back to {app}",
        "!take me (back |)to {app}",
        "!(let me see|i want to see|show) {app} (again|now|)",
        "!(tab|alt tab|cycle) (over |)to {app}",
    ],
    "open_url": [
        "(go to|open|open up|pull up|navigate to|visit|load|bring up|head to|browse to) {url}",
        "(open|go to) (the |)(website|site|page|url|link) {url}",
        "(open|load) {url} in (safari|chrome|the browser|a new tab)",
        "(go|get) (me |)(over |)to {url}",
        "!take me to {url}",
        "!can you (bring up|show me) {url}",
        "!i want to (go to|see|visit|check) {url}",
    ],
    "web_search": [
        "(search|search for|search up|look up|google|search the web for|search online for|do a search for) {query}",
        "(search|look up|google) {query} (on google|on the web|online|on the internet|on bing)",
        "(google|search) (for |){query} (for me|please|real quick|)",
        "(do|run) a (google |web |)search (for|on) {query}",
        "(search google|search the internet|search online|search the web) for {query}",
        "(look|check) online (for |){query}",
        "(find|get) me (some |)(info|information|results) (on|about) {query}",
        "!(i need|i want) to (look up|research|read about) {query}",
        "!what does (google|the internet) say about {query}",
        "!(pull up|bring up) (search results|results) for {query}",
    ],
    "volume_set": [
        "(set|put|turn|change|bring|adjust) (the |)(volume|sound|audio) (to|at|down to|up to) {level}",
        "(volume|sound) (to|at|) {level}",
        "turn <vol> (down|up) to {level}",
        "(make|set) (it|the volume) {level}",
        "(can you |)(put|set) the (volume|sound) level (to|at) {level}",
        "turn (the volume|it|the sound) to {level}",
        "(volume|sound) level {level}",
        "!(drop|lower|raise|bump) (the |)volume (down |up |)to {level}",
        "!i want the volume at {level}",
        "!(make|keep) it at {level}",
    ],
    "volume_up": [
        "(turn|crank|bump|pump) <vol> up (a bit|a little|a lot|some|more|a notch|)",
        "(turn|crank) up <vol>",
        "(louder|a little louder|make it louder|louder please|bit louder)",
        "(volume|sound) up",
        "(raise|increase|boost) (the |)(volume|sound|audio) (a bit|a little|some|)",
        "!(it's|this is) too quiet",
        "!(up|raise) the volume (a touch|)",
        "!i can't hear (it|this|anything)",
    ],
    "volume_down": [
        "(turn|bring) <vol> down (a bit|a little|a notch|some|)",
        "(turn|bring) down <vol>",
        "(quieter|a little quieter|make it quieter|softer|bit quieter)",
        "(volume|sound) down",
        "(lower|decrease|reduce) (the |)(volume|sound|music|audio) (a bit|a little|some|)",
        "!(it's|this is|that's) too loud",
        "!(tone|dial) it down",
    ],
    "mute": [
        "mute (it|the sound|the audio|everything|the volume|my mac|the computer|)",
        "(silence|kill the sound|kill the audio|turn off the sound|sound off)",
        "(mute|silence) (the |)(speakers|audio|music) (please|for a sec|)",
        "!(go|make it) silent",
        "!no sound (please|)",
    ],
    "media_play": [
        "(play|resume|unpause|start) (the |)(music|song|track|playback|audio|my music|)",
        "(hit|press) play",
        "(play|put on) some music",
        "(continue|resume) playing (the music|)",
        "(start|keep) the music (going|playing)",
        "!let's get some music going",
        "!(play|resume) whatever was playing",
    ],
    "media_pause": [
        "pause (the |)(music|song|track|playback|audio|it|this|)",
        "stop (the |)(music|song|playback|track)",
        "(hit|press) pause",
        "!hold the music",
        "!(pause|stop) what's playing",
        "!put the (music|song) on pause",
    ],
    "media_next": [
        "(next|skip) (song|track|tune|)",
        "(skip|skip past|skip over) (this|the) <song>",
        "(play|go to) the next <song>",
        "skip (it|ahead|forward|this)",
        "skip to the next (song|track)",
        "!next one (please|)",
        "!(i don't like this song|not this song) (skip it|next|)",
    ],
    "media_previous": [
        "(previous|last) (song|track)",
        "go back (a song|a track|one song|to the (previous|last) (song|track))",
        "(play|go to) the (previous|last) <song> (again|)",
        "back (one |a |)(song|track)",
        "!replay the last song",
        "!rewind to the (previous|last) (song|track)",
    ],
    "new_tab": [
        "(open|make|create|start|give me) (a |)(new|another|fresh|blank) tab",
        "new tab",
        "(open|pop open) (a |)(new |)browser tab",
        "!can i get a new tab",
        "!(add|spawn) (a |)tab",
    ],
    "close_window": [
        "(close|shut) (this|the|that) (window|tab|page)",
        "close (it|this|that)",
        "close (the |)(current|front|frontmost) (window|tab)",
        "(close|kill) (this|the) tab",
        "!get rid of (this|that) (window|tab)",
        "!(i'm |)done with this (window|tab) (close it|)",
    ],
    "screenshot": [
        "(take|grab|get|make|capture|snap) (a |)(screenshot|screen shot|screen grab|screen capture)",
        "screenshot (this|that|it|the screen|)",
        "(capture|snap) (the |)(screen|display)",
        "(take|grab) a (picture|snapshot) of (the|my) screen",
        "!(save|get) an image of (my|the) screen",
        "!screen cap (this|)",
    ],
    "type_text": [
        "(type|write|enter|type out|write out|input|put in) {text}",
        "type (the words|the text|this|) {text}",
        "(type in|enter the text|type the following) {text}",
        "write (back |)(saying |){text}",
        "!dictate {text}",
        "!(punch|key) in {text}",
    ],
    "press_keys": [
        "(press|hit|push|tap|do) {keys}",
        "(press|hit) the {keys} (key|keys|button)",
        "(press|hit|use|do) (the |)(shortcut|keyboard shortcut|key combo) {keys}",
        "(press|hit) {keys} (for me|again|now|)",
        "!(send|give it) {keys}",
        "!(smash|mash) {keys}",
    ],
    "run_command": [
        "(run|execute|exec) {command}",
        "run the command {command}",
        "(run|execute) {command} (in the terminal|in terminal|for me|in the shell|)",
        "(in the terminal|in terminal) (run|execute) {command}",
        "(go ahead and |)run {command} (now|again|)",
        "!(kick off|fire off) {command}",
        "!(do|try) {command} in the (terminal|shell)",
    ],
    "new_terminal": [
        "(open|launch|start|give me|pop open|spin up|bring up) (a|a new|a fresh|another|new) terminal "
        "(window|tab|session|)",
        "new terminal (window|tab|)",
        "(open|start|launch) (a|a new|another) terminal (window |)(that runs|running|to run|with) {command}",
        "(open|start) (a|a new) terminal and have it run {command}",
        "!(i need|give me) a (new |fresh |)(terminal|shell)",
        "!new shell (window|)",
        "!(spawn|make) a terminal (window |)(that runs|running) {command}",
    ],
    "start_claude": [
        "(start|open|launch|spin up|fire up|kick off|create|begin) (a |)(new |fresh |)(claude code|claude) "
        "(session|instance|agent|chat) <loc> <pr>",
        "(start|open|launch|run) claude code <loc> <pr>",
        "(start|launch|run|open) claude <locreq> <pr>",
        "new claude (code |)session <loc> <pr>",
        "(ask|tell|get) claude (code |)to {prompt} (in {path}|in the {path} (repo|folder)|)",
        "!(get|have) claude (code |)(going|running|started) <loc> <pr>",
        "!(i want|i need) (a |)(new |)claude (code |)session <loc> <pr>",
        "!(start|open) claude (code |)(up |)and (have it|get it to|ask it to) {prompt}",
    ],
    "create_note": [
        "(make|create|start|add|write) (a |)(new |quick |)note (called|titled|named) {title}",
        "(make|create|start|add) (a |)(new |)note (called|titled|named) {title} (that says|saying|with) {ntext}",
        "(make|create) a note (called|titled) {title} and (put|write) {ntext} in it",
        "(take|make|jot|write) (down |)(a |)note (that says|saying|) {ntext}",
        "(note to self|jot down|write down) {ntext}",
        "(new|create a) note {title}",
        "(create|make) (a |)note about {title}",
        "!(put|add) {ntext} (in|to) (a new note|my notes|notes)",
        "!(save|make) a note (for me |)(that says |){ntext}",
    ],
    "find_file": [
        "(find|locate|look for|track down|where is|where's) (my|the|that|) {fquery} (file|document|doc|)",
        "(search|look through) (my files|my computer|my mac|finder|spotlight) for {fquery}",
        "(find|search for|look for) (the |a |)(file|files|document|documents) (called|named|titled|) {fquery}",
        "(find|get) me (my|the) {fquery} (file|)",
        "!(do i have|is there) a file called {fquery}",
        "!(dig up|hunt down) (my|the) {fquery} (file|)",
        "!spotlight search {fquery}",
    ],
    "click": [
        "(click|click on|press|tap|tap on|hit|select|push) (the |){target} (button|link|tab|option|icon)",
        "(click|click on|tap|tap on|select) (the |){target}",
        "(click|press|hit) (the |){target} (button |)(in|on) {app}",
        "(click|select) (the |){target} (menu|menu item|checkbox|link)",
        "!(go ahead and |)(click|press) (where it says|the one that says) {target}",
        "!(mash|smack) the {target} button",
    ],
    "read_screen": [
        "(read|read me|tell me) what's on (the|my) screen",
        "(what's|what is) on (the|my) screen (right now|)",
        "read (the|my) screen (to me|out loud|aloud|)",
        "(read|read me|tell me) what's in {app}",
        "(what does|what's) {app} (say|showing|show)",
        "read (out |)(the |){app} (window|screen|)",
        "!(look at|check) (my|the) screen and (tell me|read me) what it says",
        "!(read|say) (out loud |)what {app} (says|is showing)",
    ],
    "cancel": [
        "(never mind|nevermind|cancel|cancel that|cancel it|forget it|forget that|stop|stop that|stop it|abort|"
        "don't do that|no stop|wait no|scratch that|actually never mind|hold on stop|no no no|no cancel|"
        "stop stop|stop stop stop)",
        "(no |oh |wait |)(never mind|cancel that|forget it|abort that) (please|)",
        "!(call it off|don't bother|leave it)",
    ],
    "confirm": [
        "(yes|yeah|yep|yup|sure|ok|okay|confirm|confirmed|do it|go ahead|yes please|sounds good|go for it|"
        "that's right|correct|affirmative|absolutely|please do)",
        "(yes|yeah|yep|ok|okay|sure) (do it|go ahead|go for it|please|that's right|confirm|)",
        "!(send it|make it so|ship it)",
    ],
    "complex": [
        "figure out why (the build|the tests|ci|the deploy|my code|the app) (is|are|keeps) (failing|crashing|broken)"
        " (and fix it|and fix them|and tell me why|)",
        "(summarize|give me a summary of|tldr) (this|the) (page|article|email|document|thread|video|pdf) (for me|)",
        "reply to {person}'s (last|latest) (email|message) and (tell|say to) (her|him|them) (i'll be late|yes|"
        "i'm in|that works|we'll talk tomorrow)",
        "find the (cheapest|best|fastest) (flight|hotel|train) to {city} (next week|this weekend|in march|)",
        "compare the (prices|specs|reviews) (in|on) these (two |)tabs (and tell me which is (cheaper|better)|)",
        "(read|go through) my (unread |new |)(emails|messages|slack messages|notifications) and (tell me|"
        "summarize) (what's important|which ones matter|the important ones|them)",
        "(clean up|organize|tidy up) my (desktop|downloads folder|documents) (by (file type|date)|)",
        "look at (this|the) (error|stack trace|crash log|warning) and (tell me|explain) what (it means|happened|"
        "went wrong)",
        "draft an email to {person} about {ctopic}",
        "(move|copy) all the (screenshots|pdfs|images) (on|from) my (desktop|downloads) (into|to) (a new folder|"
        "my documents|the trash)",
        "explain what (this code|this function|this error|this page|this) (does|means|is)",
        "(what's|what is) wrong with (my wifi|this code|my computer|the build|my mac)",
        "(what's|what is) the weather (going to be |)(like |)(today|tomorrow|this weekend|in {city})",
        "(set an alarm|set a timer|remind me) (for|in) (seven am|ten minutes|an hour|tomorrow morning)",
        "remind me to {task} (tomorrow|later|tonight|when i get home)",
        "send a message to {person} (saying|that says) (i'm on my way|i'll be late|happy birthday)",
        "(book|schedule) a meeting with {person} (for|on) (tomorrow|friday|next week) (at (three|noon)|)",
        "(check|look in) {c_app} (and see|to see) if {person} (replied|answered|messaged me)",
        "(fill out|complete) this form (with my info|for me|)",
        "(rename|resize|convert) all (these|the) (files|images|photos) (to lowercase|to png|by date|)",
        "(figure out|find out|check) which (process|app) is (using|eating) all (the|my) (cpu|memory|ram|battery) "
        "(and (kill|quit) it|)",
        "translate this (page|email|text) (into|to) (spanish|french|arabic|japanese)",
        "find that (article|video|tab|website) i was (reading|watching|looking at) (yesterday|earlier|this morning)",
        "(set up|create) a new (python|react|rust|node) project (with (a virtual environment|typescript|tests)|"
        "in {c_path}|)",
        "help me (write|draft) a (cover letter|toast|tweet|thank you note) (for {person}|)",
        "(make|change) the (font|text) (in this document|on this page|) (bigger|smaller|bold)",
        "(order|buy) (more |)(paper towels|coffee beans|cat food|printer ink) on amazon",
        "(check|see) if the (deploy|build|backup|upload) (went through|finished|worked)",
        "(go through|review) (the|my) (pull requests|prs|open issues) and (merge|close|approve) the (easy|old|small) "
        "ones",
        "(tell me what's|what's) on my calendar (today|tomorrow|this week)",
        "how much (space|storage|battery) (do i have left|is left)",
        "(save|download) (this|that) (image|pdf|file) to my (desktop|downloads)",
        "(make|create) a playlist (of|with) (my favorite songs|chill music|the songs from this album)",
        "do (the same thing|that) (again|as yesterday)",
        "(undo|revert) (that|what you just did|the last change)",
        "(take|copy) the (text|table|numbers) (from|on) (this|the) (page|screen) and (put|paste) (it|them) "
        "(into|in) {c_app}",
        "why is my (mac|computer|laptop|fan) so (slow|loud|hot)",
        "(find|get) me a (good|cheap) (restaurant|hotel) in {city} (for (tonight|friday)|)",
        "(write|send) (a|my) (weekly|daily) (update|report) to {person} (based on|using) (my commits|my calendar)",
        "(look at|check) what's on my screen and (help me|tell me what to do)",
        "!(plan|map out) (a|my) (trip|weekend) (to|in) {city}",
        "!(sort|go through) my inbox and (archive|delete) the (spam|newsletters|old stuff)",
        "!(figure out|work out) how much i spent on {ctopic} (this month|last month|)",
        "!(read|check) the logs and (tell me|figure out) what (broke|crashed)",
        "!(update|upgrade) all my (apps|packages|dependencies) and (restart|reboot) (if needed|after)",
    ],
    "unknown": [
        "(hmm|hmmm|testing|testing testing|testing one two three|hello|hi|hey there|what|huh|blah blah|nothing|"
        "oops|sorry wrong window|i was talking to someone else|how are you|good morning|thank you|is this on|"
        "can you hear me|wait what|um|uh|lol)",
        "!(sorry|oh) (that wasn't for you|not you|i wasn't talking to you)",
    ],
}

WEIGHTS = {
    "open_app": 9, "quit_app": 4, "switch_app": 4, "open_url": 6, "web_search": 8, "volume_set": 5, "volume_up": 3,
    "volume_down": 3, "mute": 2, "media_play": 2.5, "media_pause": 2, "media_next": 2.5, "media_previous": 2,
    "new_tab": 2.5, "close_window": 2.5, "screenshot": 2.5, "type_text": 5, "press_keys": 4, "run_command": 5,
    "new_terminal": 4, "start_claude": 6, "create_note": 4.5, "find_file": 4, "click": 4, "read_screen": 3,
    "complex": 7, "cancel": 0, "confirm": 0, "unknown": 0,
}
SINGLE_ONLY = {"cancel": 1.6, "confirm": 1.6, "unknown": 1.0}   # only as whole (usually one-clause) utterances

CLAUSE_PREFIXES = ("can you", "could you", "could you please", "please", "i want you to", "i need you to",
                   "go ahead and", "can you please", "would you", "i'd like you to", "just", "now", "quickly",
                   "let's", "can you go ahead and", "i want to", "help me", "you can")
CLAUSE_SUFFIXES = ("please", "for me", "real quick", "now", "thanks", "if you can", "right now", "quickly",
                   "for a sec", "asap")
UTT_PREFIXES = ("ok so", "okay", "alright", "so", "um", "uh", "hey", "hey vox", "vox", "ok vox", "so um", "right so",
                "ok um", "alright so", "yo", "okay so", "hey so", "um okay", "hi", "alright um")
UTT_SUFFIXES = ("thanks", "thank you", "so yeah", "please", "that's it", "that's all", "cool", "and that's it",
                "thanks a lot", "ok", "yeah")
JOINERS = (("and", 10), ("then", 9), ("and then", 9), ("after that", 3), ("also", 2), ("and also", 2.5),
           ("once that's done", 1.5), (",", 5), (", then", 4), (", and", 3), (", and then", 2), ("next", 1),
           ("and after that", 1.5), ("then also", 1), ("plus", 0.6), ("and when that's done", 0.8),
           ("afterwards", 0.6), ("and finally", 1), ("finally", 0.6), (".", 2.5), (". then", 1.5),
           (". also", 0.8), (". after that", 0.6), ("and next", 0.5), ("oh and", 1), ("oh and also", 0.5),
           ("and um", 1.2), ("then uh", 1), ("and uh", 1.2), ("", 1.5), ("and then also", 0.6),
           ("once you're done", 0.5), ("when that's finished", 0.4), ("then after that", 0.6), ("and like", 0.6),
           ("and then um", 0.6), ("um then", 0.6))
FILLERS = ("um", "uh", "like", "you know", "i mean", "uhh", "umm", "er", "hmm", "uh like", "so")
DROPPABLE = frozenset(("the", "a", "an", "my", "to"))


# =================================================================================== template engine ============

_GROUP = re.compile(r"\(([^()]*)\)")
_PH = re.compile(r"\{(\w+)\}")


def expand(template: str, rng: random.Random) -> str:
    s = template
    for k, v in MACROS.items():
        s = s.replace(k, v)
    while True:
        m = _GROUP.search(s)
        if not m:
            break
        s = s[:m.start()] + rng.choice(m.group(1).split("|")) + s[m.end():]
    return re.sub(r"\s+", " ", s).strip()


@dataclass
class Piece:
    text: str
    slot: str | None = None


class Gen:
    """Draws entity surfaces. held=True draws from the held-out pools (gen split)."""

    def __init__(self, rng: random.Random, held: bool, style: str, split: str = "train"):
        self.rng, self.held, self.style, self.split = rng, held, style, split

    def p(self, x: float) -> bool:
        return self.rng.random() < x

    def pick(self, pool: Pool):
        return pool.pick(self.rng, self.held)

    def fill_pattern(self, pat: str) -> str:
        subs = {"product": PRODUCTS, "task": TASKS, "city": CITIES, "food": FOODS, "concept": CONCEPTS,
                "team": TEAMS, "company": COMPANIES, "country": COUNTRIES, "name": NAMES}
        return _PH.sub(lambda m: self.pick(subs[m.group(1)]), pat)

    def phrase(self, lo: int = 1, hi: int = 4) -> str:
        words = [self.rng.choice(COMMON_WORDS) for _ in range(self.rng.randint(lo, hi))]
        if len(words) >= 3 and self.p(0.25):
            words.insert(self.rng.randint(1, len(words) - 1), self.rng.choice(("and", "then", "with", "for")))
        return " ".join(words)

    def pseudo_name(self) -> str:
        w = "".join(self.rng.choice(SYLLABLES) for _ in range(self.rng.randint(2, 3)))
        return w if self.p(0.75) else w + " " + "".join(self.rng.choice(SYLLABLES) for _ in range(2))

    def open_vocab(self) -> bool:
        return self.split in ("train", "dev") and self.p(OPEN_VOCAB_P)

    # ---- slot samplers: return list of Piece
    def app(self) -> list[Piece]:
        if self.open_vocab():
            s = self.pseudo_name()
            return [Piece(s.title() if self.style == "whisper" else s, "app")]
        canon, aliases = self.pick(APPS)
        s = self.rng.choice(aliases)
        if self.style == "whisper" and self.p(0.7):
            s = canon if self.p(0.6) else s.title()
        return [Piece(s, "app")]

    def url(self) -> list[Piece]:
        d = self.pick(DOMAINS)
        if self.p(0.25) and not d.startswith("localhost"):
            d += self.rng.choice(URL_PATHS)
        if self.p(0.08) and d.count(".") == 1:
            d = "www." + d
        spoken = self.p(0.25 if self.style == "whisper" else 0.6)
        if spoken:
            s = d
            for sym, word in ((".", " dot "), ("/", " slash "), (":", " colon "), ("-", " dash ")):
                s = s.replace(sym, word)
            s = re.sub(r"\s+", " ", s).strip()
        else:
            s = ("https://" + d) if self.p(0.06) else d
        return [Piece(s, "url")]

    def query(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(1, 5), "query")]
        q = self.fill_pattern(self.pick(QUERY_PATTERNS))
        if self.p(0.1):
            q += " " + self.rng.choice(QUERY_TIME)
        if self.p(0.06) and not q.startswith(("how", "what", "who", "where", "is ", "the ")):
            q = "the " + q
        return [Piece(q, "query")]

    def fquery(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(1, 3) + self.rng.choice(("", "", ".pdf", ".txt", ".py", ".docx")), "query")]
        return [Piece(self.pick(FILE_QUERIES), "query")]

    def level(self) -> list[Piece]:
        r = self.rng.random()
        n = self.rng.choice((0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 90, 95, 100)
                            if self.p(0.7) else tuple(range(0, 101)))
        digits = self.style == "whisper"
        if r < 0.04:
            return [Piece(self.rng.choice(("half", "max", "a quarter", "halfway")), "level")]
        if digits:
            if r < 0.45:
                return [Piece(f"{n}%", "level")]
            if r < 0.75:
                return [Piece(str(n), "level")]
            if r < 0.9:
                return [Piece(str(n), "level"), Piece("percent")]
            return [Piece(_num_words(n, self.rng), "level")]
        if r < 0.5:
            return [Piece(_num_words(n, self.rng), "level")]
        if r < 0.75:
            return [Piece(_num_words(n, self.rng), "level"), Piece("percent")]
        if r < 0.9:
            return [Piece(str(n), "level")]
        return [Piece(str(n), "level"), Piece("percent")]

    def text(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(1, 7), "text")]
        return [Piece(self.fill_pattern(self.pick(TEXTS)), "text")]

    def ntext(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(2, 6), "text")]
        return [Piece(self.pick(NOTE_TEXTS), "text")]

    def keys(self) -> list[Piece]:
        # held-out key combos are a deterministic ~1/7 of the space (by crc); train never sees them
        for _ in range(30):
            s = self._draw_keys()
            if (_crc(s) % 7 == 0) == self.held:
                break
        return [Piece(s, "keys")]

    def _draw_keys(self) -> str:
        r = self.rng.random()
        if r < 0.35:
            return self.rng.choice(KEY_COMMON)
        if r < 0.6:
            s = self.rng.choice(KEY_SINGLE)
            return s[4:] if s.startswith("the ") and self.p(0.5) else s
        mods = self.rng.sample(KEY_MODS, self.rng.choice((1, 1, 2)))
        sep = self.rng.choice((" ", " ", " ", "+", " plus "))
        return sep.join(mods + [self.rng.choice(KEY_KEYS)])

    def command(self) -> list[Piece]:
        c = self.pick(COMMANDS)
        if self.style == "asr" and " -" in c and self.p(0.3):
            c = c.replace(" --", " dash dash ").replace(" -", " dash ")
        return [Piece(c, "command")]

    def prompt(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.rng.choice(("fix", "add", "update", "make", "write", "build", "remove", "change"))
                          + " " + self.phrase(1, 5), "prompt")]
        if self.p(0.4):
            return [Piece(self.pick(PROMPT_FIXED), "prompt")]
        return [Piece(f"{self.pick(PROMPT_VERBS)} {self.pick(PROMPT_THINGS)}", "prompt")]

    def path(self) -> list[Piece]:
        if self.open_vocab():
            w = self.rng.choice((self.pseudo_name().replace(" ", "-"), self.rng.choice(COMMON_WORDS)))
            return [Piece(self.rng.choice((w, w, f"~/code/{w}", f"~/projects/{w}")), "path")]
        return [Piece(self.pick(PATHS), "path")]

    def title(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(1, 3), "title")]
        return [Piece(self.pick(TITLES), "title")]

    def target(self) -> list[Piece]:
        if self.open_vocab():
            return [Piece(self.phrase(1, 2), "target")]
        return [Piece(self.pick(TARGETS), "target")]

    # ---- non-slot placeholders (complex templates): plain text
    def raw(self, name: str) -> str:
        if name == "c_app":
            return self.rng.choice(self.pick(APPS)[1])
        if name == "c_path":
            return self.pick(PATHS)
        if name == "person":
            return self.pick(PERSONS)
        if name == "city":
            return self.pick(CITIES)
        if name == "ctopic":
            return self.pick(CTOPICS)
        if name == "task":
            return self.pick(TASKS)
        raise KeyError(name)


SLOT_PH = {"app", "url", "query", "fquery", "level", "text", "ntext", "keys", "command", "prompt", "path", "title",
           "target"}


def _crc(s: str) -> int:
    return zlib.crc32(s.encode())


def template_pieces(template: str, g: Gen) -> list[Piece]:
    s = expand(template, g.rng)
    s = _PH.sub(lambda m: m.group(0) if m.group(1) in SLOT_PH else g.raw(m.group(1)), s)
    out: list[Piece] = []
    pos = 0
    for m in _PH.finditer(s):
        out.extend(Piece(w) for w in s[pos:m.start()].split())
        out.extend(getattr(g, m.group(1))())
        pos = m.end()
    out.extend(Piece(w) for w in s[pos:].split())
    return out


def split_templates(intent: str) -> tuple[list[str], list[str]]:
    train = [t for t in T[intent] if not t.startswith("!")]
    held = [t[1:] for t in T[intent] if t.startswith("!")]
    return train, held


# ===================================================================================== noise ====================

def add_noise(pieces: list[Piece], g: Gen) -> list[Piece]:
    rng = g.rng
    ps = list(pieces)
    free = [i for i, p in enumerate(ps) if p.slot is None]
    # restart: "open sa- open safari"
    if len(ps) >= 2 and g.p(0.06):
        k = rng.randint(1, min(3, len(ps)))
        frag = [Piece(p.text.split()[0] if p.slot else p.text) for p in ps[:k]]
        last = frag[-1].text
        if len(last) >= 3 and g.p(0.7):
            frag[-1] = Piece(last[:rng.randint(1, len(last) - 1)] + "-")
        ps = frag + ps
        free = [i for i, p in enumerate(ps) if p.slot is None]
    # duplicated word: "open open safari"
    if free and g.p(0.04):
        i = rng.choice(free)
        ps.insert(i, Piece(ps[i].text))
    # dropped function word
    drop = [i for i, p in enumerate(ps) if p.slot is None and p.text in DROPPABLE]
    if drop and g.p(0.06):
        ps.pop(rng.choice(drop))
    # fillers between words
    n_fill = 0
    if g.p(0.18):
        n_fill = 1 + (g.p(0.25))
    for _ in range(n_fill):
        i = rng.randint(0, len(ps))
        ps.insert(i, Piece(rng.choice(FILLERS)))
    return ps


# ================================================================================= utterances ===================

def _pick_weighted(rng: random.Random, items: list[tuple[str, float]]) -> str:
    tot = sum(w for _, w in items)
    r = rng.random() * tot
    for k, w in items:
        r -= w
        if r <= 0:
            return k
    return items[-1][0]


_CLAUSE_N = [(1, 0.27), (2, 0.29), (3, 0.2), (4, 0.12), (5, 0.07), (6, 0.05)]
_INTENT_W = [(k, w) for k, w in WEIGHTS.items() if w > 0]
_SINGLE_W = list(SINGLE_ONLY.items())
_NO_PREFIX = {"cancel", "confirm", "unknown", "complex"}


def gen_clause(intent: str, g: Gen, use_held_template: bool) -> list[Piece]:
    tr, hd = split_templates(intent)
    pool = hd if (use_held_template and hd) else tr
    pieces = template_pieces(g.rng.choice(pool), g)
    if intent not in _NO_PREFIX:
        if g.p(0.2):
            pieces = [Piece(w) for w in g.rng.choice(CLAUSE_PREFIXES).split()] + pieces
        if g.p(0.08):
            pieces = pieces + [Piece(w) for w in g.rng.choice(CLAUSE_SUFFIXES).split()]
    return add_noise(pieces, g)


def _join_text(clauses: list[list[Piece]]) -> tuple[str, list[int], list[tuple[str, int, int]]]:
    text, starts, slots = "", [], []
    for ci, ps in enumerate(clauses):
        for pi, p in enumerate(ps):
            attach = p.text in (",", ".", "?", "!")
            if text and not attach:
                text += " "
            if pi == 0:
                starts.append(len(text))
            s = len(text)
            text += p.text
            if p.slot:
                slots.append((p.slot, s, len(text)))
    return text, starts, slots


def _style_text(text: str, style: str) -> str:
    """Whisper-style capitalization: first letter and the first letter after . ? ! (same length, offsets hold)."""
    if style != "whisper":
        return text
    return re.sub(r"(^|[.?!]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), text)


def gen_utterance(rng: random.Random, split: str) -> Example:
    """split: train/dev (no held-out material), gen (held entities + held templates half the time),
    gen_entity (held entities, train templates), gen_template (held templates whenever an intent has one)."""
    held = split in ("gen", "gen_entity")
    p_held_template = {"gen": 0.5, "gen_template": 1.0}.get(split, 0.0)
    style = _pick_weighted(rng, [("asr", 0.55), ("whisper", 0.3), ("mixed", 0.15)])
    g = Gen(rng, held, style, split)
    if g.p(0.09):
        intents = [_pick_weighted(rng, _SINGLE_W)]
        if intents[0] in ("cancel", "unknown") and g.p(0.12):   # "open safari ... actually never mind"
            intents = [_pick_weighted(rng, _INTENT_W)] + intents
    else:
        n = int(_pick_weighted(rng, [(str(k), w) for k, w in _CLAUSE_N]))
        intents = [_pick_weighted(rng, _INTENT_W) for _ in range(n)]
    use_held = [g.p(p_held_template) for _ in intents]
    if split == "gen" and not any(use_held) and not any(INTENTS[i] for i in intents):
        use_held[0] = True
    clauses: list[list[Piece]] = []
    for ci, it in enumerate(intents):
        ps = gen_clause(it, g, use_held[ci])
        if ci > 0:
            j = _pick_weighted(rng, list(JOINERS))
            if style == "asr":
                j = j.replace(", ", "").replace(". ", "").replace(",", "").replace(".", "")
            ps = [Piece(w) for w in _split_joiner(j)] + ps
        clauses.append(ps)
    if g.p(0.22):
        clauses[0] = [Piece(w) for w in rng.choice(UTT_PREFIXES).split()] + clauses[0]
    if g.p(0.08):
        clauses[-1] = clauses[-1] + [Piece(w) for w in _split_joiner(rng.choice(UTT_SUFFIXES))]
    if style != "asr" and g.p(0.5):
        clauses[-1] = clauses[-1] + [Piece(rng.choice((".", ".", "?", "!")) if intents[-1] in ("complex", "unknown")
                                           else ".")]
    text, starts, slots = _join_text(clauses)
    text = _style_text(text, style)
    return assemble(text, list(zip(starts, intents)), slots, split=split, meta={"style": style})


def _split_joiner(j: str) -> list[str]:
    out = []
    for w in j.split():
        if w.startswith(",") or w.startswith("."):
            out.append(w[0])
            if w[1:]:
                out.append(w[1:])
        else:
            out.append(w)
    return out


SPLIT_SEEDS = {"train": 1, "dev": 2, "gen": 3, "gen_entity": 4, "gen_template": 5}
OPEN_VOCAB_P = 0.15


def generate(n: int, split: str = "train", seed: int | None = None) -> list[Example]:
    """Deterministic: same (n, split, seed) -> identical examples."""
    rng = random.Random(SPLIT_SEEDS.get(split, 0) * 1_000_003 + (seed or 0))
    out = []
    while len(out) < n:
        try:
            out.append(gen_utterance(rng, split))
        except ValueError:   # a rare unalignable combination; skip deterministically
            continue
    return out


def template_count() -> dict[str, tuple[int, int]]:
    return {k: (len(split_templates(k)[0]), len(split_templates(k)[1])) for k in T}

