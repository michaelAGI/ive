## Moving terminals: Codex windows told apart, and a move that finishes even when interrupted

Several Codex windows in the same folder no longer block each other. IVE works out which conversation belongs to which window from when each one started. Where that is not certain (a conversation begun or resumed inside Codex with /new or /resume, or two windows opened within seconds of each other), the window still moves, and Codex shows its own list so you pick the conversation. A Codex or Claude Code started with its own configuration folder (CODEX_HOME, CLAUDE_CONFIG_DIR) keeps it.

An agent is not interrupted by a move. A terminal stays where it is while Codex is in a turn (long turns and turns of its helper agents included), while Claude Code is working or waiting for your answer, and while a Codex window keeps redrawing. IVE looks again right before it ends anything.

What you set at the start moves with the agent. Besides the model and the permission mode, that now includes tools you took away, the sandbox, settings files and Codex config overrides. If IVE cannot carry an option over exactly, the terminal stays and says why.

Bringing a terminal in is safe against interruptions. IVE writes down where the terminal continues before it ends it outside, and the new tab's shell resumes the conversation itself. If the window reloads or IVE restarts in between, the move finishes the next time the tab opens. IVE types nothing into a terminal you have already used. It shows the command instead, with a button to copy it.

Handing a tab out waits for Terminal. The session only leaves IVE once Terminal runs it and the agent is still running a moment later. Until then the tab shows that it is on its way and cannot be closed or typed into. If Terminal does not take it over, the session stays in IVE and says why.

Also fixed: closing a tab goes to the next tab of the strip, and the pop-up for sessions that need you no longer covers the terminal's buttons.
