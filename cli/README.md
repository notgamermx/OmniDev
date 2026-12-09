# OmniDev CLI

Install the Python project, then use `omnidev --help`. The installed CLI supports engine startup, streaming and interactive chat, shared conversations, projects, agents, task execution and cancellation, files, terminal commands, and scoped memory. See the root README for examples. `OMNIDEV_URL` and `OMNIDEV_TOKEN` configure remote access.

## Task controls

```text
omnidev tasks get 7
omnidev tasks pause 7
omnidev tasks resume 7
omnidev tasks cancel 7
```

Pause finishes the current operation before waiting. Resume uses the existing worker. Cancellation interrupts active model/tool operations. The task time budget continues during a pause. Inspect task history and files after a failure or interrupted engine restart before creating replacement work.
