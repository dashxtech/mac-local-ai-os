"""167L: ready-made workflow templates (from the Master Plan example)."""

TEMPLATES = [
    {
        "id": "daily-security-review",
        "name": "Daily security review",
        "description": "Every day at 08:00: update the repository, Security Agent looks for "
                       "vulnerabilities, Developer Agent prepares fixes, Reviewer checks them, "
                       "then you approve.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Every day 08:00", "x": 40, "y": 160,
                 "config": {"schedule": "0 8 * * *", "timezone": "local"}},
                {"id": "pull", "type": "shell", "name": "Git pull", "x": 260, "y": 160,
                 "config": {"command": "git pull --ff-only", "workspace": "", "network": True},
                 "retry": {"max": 3, "delay": 30}},
                {"id": "audit", "type": "agent", "name": "Security audit", "x": 480, "y": 160,
                 "config": {"agent_id": "security", "workspace": "",
                            "prompt": "Review the repository in your workspace for security "
                                      "problems introduced recently (git log -20, git diff). "
                                      "List findings by severity. If there are none, answer "
                                      "exactly: NO FINDINGS."}},
                {"id": "any", "type": "condition", "name": "Findings?", "x": 700, "y": 160,
                 "config": {"left": "{{nodes.audit.output}}", "op": "not_contains",
                            "right": "NO FINDINGS"}},
                {"id": "fix", "type": "agent", "name": "Prepare fixes", "x": 920, "y": 80,
                 "config": {"agent_id": "developer", "workspace": "",
                            "prompt": "Fix these security findings with minimal changes and "
                                      "run the tests:\n\n{{nodes.audit.output}}"}},
                {"id": "review", "type": "agent", "name": "Review & tests", "x": 1140, "y": 80,
                 "config": {"agent_id": "reviewer", "workspace": "",
                            "prompt": "Check the uncommitted changes (git diff) against these "
                                      "findings and run the tests:\n\n{{nodes.audit.output}}"}},
                {"id": "approve", "type": "approval", "name": "Your approval", "x": 1360, "y": 80,
                 "config": {"title": "Accept the security fixes?",
                            "details": "Findings:\n{{nodes.audit.output}}\n\nReview:\n"
                                       "{{nodes.review.output}}"}},
                {"id": "done", "type": "notify", "name": "Notify", "x": 1580, "y": 80,
                 "config": {"title": "Security fixes approved",
                            "body": "Commit them in Workspaces."}},
                {"id": "clean", "type": "notify", "name": "All clean", "x": 920, "y": 260,
                 "config": {"title": "Daily security review: no findings", "body": ""}},
            ],
            "edges": [
                {"from": "start", "to": "pull"}, {"from": "pull", "to": "audit"},
                {"from": "audit", "to": "any"},
                {"from": "any", "to": "fix", "condition": "true"},
                {"from": "any", "to": "clean", "condition": "false"},
                {"from": "fix", "to": "review"}, {"from": "review", "to": "approve"},
                {"from": "approve", "to": "done"},
            ],
        },
    },
    {
        "id": "morning-briefing",
        "name": "Morning research briefing",
        "description": "Weekdays at 07:30 the Research Agent summarizes a topic and you get a "
                       "notification.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Weekdays 07:30", "x": 40, "y": 120,
                 "config": {"schedule": "30 7 * * 1-5", "timezone": "local"}},
                {"id": "research", "type": "agent", "name": "Research", "x": 280, "y": 120,
                 "config": {"agent_id": "research",
                            "prompt": "Give me a short briefing (max 10 bullets) on new "
                                      "security advisories for Cisco, Juniper and Palo Alto "
                                      "from public sources. Cite URLs."}},
                {"id": "note", "type": "notify", "name": "Notify", "x": 520, "y": 120,
                 "config": {"title": "Morning briefing ready",
                            "body": "{{nodes.research.output}}"}},
            ],
            "edges": [{"from": "start", "to": "research"}, {"from": "research", "to": "note"}],
        },
    },
    {
        "id": "health-check",
        "name": "Service health check",
        "description": "Every 15 minutes check an HTTP endpoint; notify only when it fails.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Every 15 min", "x": 40, "y": 120,
                 "config": {"schedule": "*/15 * * * *", "timezone": "UTC"}},
                {"id": "check", "type": "http", "name": "GET health", "x": 260, "y": 120,
                 "config": {"method": "GET", "url": "http://127.0.0.1:8080/health"},
                 "retry": {"max": 2, "delay": 10}},
                {"id": "alert", "type": "notify", "name": "Alert", "x": 480, "y": 200,
                 "config": {"title": "Service is down", "body": "{{nodes.check.error}}",
                            "level": "error"}},
            ],
            "edges": [{"from": "start", "to": "check"},
                      {"from": "check", "to": "alert", "condition": "error"}],
        },
    },
    {
        "id": "weekly-work-report",
        "name": "Weekly work report",
        "description": "Fridays at 16:00: read the week's commits in a repository (set its folder on the first step), the Writer Agent "
                       "turns them into a short report and you get it as a notification.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Fridays 16:00", "x": 40, "y": 120,
                 "config": {"schedule": "0 16 * * 5", "timezone": "local"}},
                {"id": "log", "type": "shell", "name": "This week's commits", "x": 260, "y": 120,
                 "config": {"command": "git log --since='7 days ago' --no-merges --pretty='- %s (%an)'",
                            "workspace": ""}},
                {"id": "write", "type": "agent", "name": "Write the report", "x": 480, "y": 120,
                 "config": {"agent_id": "writer",
                            "prompt": "Write a short weekly report (what was done, what is next) "
                                      "from these commits. Plain language, max 12 lines:\n\n"
                                      "{{nodes.log.output}}"}},
                {"id": "note", "type": "notify", "name": "Notify", "x": 700, "y": 120,
                 "config": {"title": "Weekly report ready", "body": "{{nodes.write.output}}"}},
            ],
            "edges": [{"from": "start", "to": "log"}, {"from": "log", "to": "write"},
                      {"from": "write", "to": "note"}],
        },
    },
    {
        "id": "disk-space-watch",
        "name": "Disk space watch",
        "description": "Every day at 09:00 check free disk space; notify only when less than "
                       "15% is free.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Every day 09:00", "x": 40, "y": 120,
                 "config": {"schedule": "0 9 * * *", "timezone": "local"}},
                {"id": "df", "type": "shell", "name": "Check free space", "x": 260, "y": 120,
                 "config": {"command": "df -P / | awk 'NR==2 {gsub(\"%\",\"\",$5); "
                                       "print ($5 > 85) ? \"LOW \" $5 \"% used\" : \"OK \" $5 \"% used\"}'",
                            "workspace": ""}},
                {"id": "low", "type": "condition", "name": "Space low?", "x": 480, "y": 120,
                 "config": {"left": "{{nodes.df.output}}", "op": "contains", "right": "LOW"}},
                {"id": "alert", "type": "notify", "name": "Alert", "x": 700, "y": 60,
                 "config": {"title": "Disk space is low", "body": "{{nodes.df.output}}",
                            "level": "warning"}},
            ],
            "edges": [{"from": "start", "to": "df"}, {"from": "df", "to": "low"},
                      {"from": "low", "to": "alert", "condition": "true"}],
        },
    },
    {
        "id": "weekly-post-draft",
        "name": "Weekly social post draft",
        "description": "Mondays at 10:00 the Research Agent finds news on a topic, the Writer "
                       "Agent drafts a post, and it waits for your approval. Nothing is posted "
                       "automatically.",
        "definition": {
            "nodes": [
                {"id": "start", "type": "trigger", "name": "Mondays 10:00", "x": 40, "y": 120,
                 "config": {"schedule": "0 10 * * 1", "timezone": "local"}},
                {"id": "news", "type": "agent", "name": "Find news", "x": 260, "y": 120,
                 "config": {"agent_id": "research",
                            "prompt": "Find 3 notable news items from the last 7 days about "
                                      "local AI on Mac (Apple Silicon, MLX, open models). "
                                      "One line each with the URL."}},
                {"id": "draft", "type": "agent", "name": "Draft the post", "x": 480, "y": 120,
                 "config": {"agent_id": "writer",
                            "prompt": "Draft a short LinkedIn post (max 120 words) based on "
                                      "these items. Friendly, no hype:\n\n{{nodes.news.output}}"}},
                {"id": "approve", "type": "approval", "name": "Your approval", "x": 700, "y": 120,
                 "config": {"title": "Use this post draft?", "details": "{{nodes.draft.output}}"}},
                {"id": "note", "type": "notify", "name": "Notify", "x": 920, "y": 120,
                 "config": {"title": "Post draft approved",
                            "body": "Copy it from the workflow run and post it yourself."}},
            ],
            "edges": [{"from": "start", "to": "news"}, {"from": "news", "to": "draft"},
                      {"from": "draft", "to": "approve"}, {"from": "approve", "to": "note"}],
        },
    },
]
