# Bilibili Core Benchmark

This is the heavy-project benchmark, not a visual demo.

## Definition of done

A local Bilibili core site that can actually be used:

```text
register / login / logout
home feed
video detail + player placeholder
danmaku layer
comments
like / coin / favorite
search
user space
upload local file -> video record -> detail page
SQLite persistence across backend restart
```

## Not in scope

```text
real OSS/CDN
real transcoding
live streaming
payment
ads
full recommendation ML
remote deployment
```

## Required evidence

```text
backend pytest: all pass
backend HTTP smoke: real uvicorn requests
frontend build: exit 0
frontend route smoke: all pass
server_validator: restart + persistence + browser E2E
layout_inspector: component-level layout PASS/FAIL
ui_acceptance: page verdict
```

## Workflow

```text
examples/workflows/heavy/
```

Run `heavy` with this benchmark as the goal.  
The old `bilibili-core` workflow was removed because it duplicated `heavy`; benchmark-specific requirements belong in the goal/prompt, not in a second workflow.

Requirements for a Bilibili replication run:

```text
shared workspace retained after run
visual reference screenshots at 1440x900 / 1920x1080
pixel-level layout contract
6 pages and all core APIs
real local covers, MP4s, avatars
all backend/API/browser/layout/UI/server checks
```

## Rule

No PASS without evidence. A page that looks right but uses mock data is not done.  
A page that works but does not visually match Bilibili is also not a replication.

