# SPDX-License-Identifier: AGPL-3.0-or-later
"""Visual workflow automation: versioned DAG definitions interpreted by a durable Temporal workflow.

- `graph`: the node catalogue, node configuration models and graph validation.
- `expr`: the condition expression language (a small parser; no eval).
- `templating`: sandboxed Jinja2 templates for node fields.
- `engine`: pure DAG scheduling (which nodes are ready, branch selection, skip propagation).
- `executors`: what each activity-executed node does.
- `workflow` / `activities`: the Temporal side. `schedules`: Temporal Schedules for cron triggers.
- `service`: starting runs from the API and webhooks. `templates`: built-in starter workflows.
"""
