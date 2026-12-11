## iPhone control in fewer round trips, and terminals that move without cutting off a turn

An agent that controls your iPhone can now send up to eight steps in one call, for example tap a field, type the text and press Return, and gets one screenshot back at the end. When a step fails or its outcome is unclear, the steps after it do not run, and the agent is told which ones did.

While an agent has control, IVE keeps one connection to the iPhone open instead of starting a helper for every tap. After a step, IVE compares screenshots to see when the screen has settled instead of waiting a fixed time. The agent receives smaller screenshots (JPEG, at most 1280 pixels on the long side) and the full-size image only when it asks for one. The screen preview in Devices no longer waits for the agent's step to finish.

IVE builds the new helper on your Mac with Xcode, in the background, the first time iPhone control is used after the update. Until it is ready, control works as before, with the previous helper and full-size screenshots. If the kept connection fails, IVE switches back to the previous helper by itself.

Several Codex windows in the same folder no longer block each other. IVE works out which conversation belongs to which window from when each one started. Where that is not certain (a conversation begun or resumed inside Codex with /new or /resume, or two windows opened within seconds of each other), the window still moves, and Codex shows its own list so you pick the conversation. A Codex or Claude Code started with its own configuration folder (CODEX_HOME, CLAUDE_CONFIG_DIR) keeps it.

An agent is not interrupted by a move. A terminal stays where it is while Claude Code is working or waiting for your answer, and while a Codex window keeps redrawing. A Codex window also stays while any conversation in its folder is in a turn: its own, another Codex window's or one of a session in IVE, and the turns of the helper agents they started. An idle Codex window may therefore wait until its neighbour is done. IVE looks again right before it ends anything.

What you set at the start moves with the agent. Besides the model and the permission mode, that now includes tools you took away, the sandbox, settings files and Codex config overrides. If IVE cannot carry an option over exactly, the terminal stays and says why.

Bringing a terminal in is safe against interruptions. IVE writes down where the terminal continues as soon as its tab exists, before it ends anything outside, and the new tab's shell resumes the conversation itself. If the window reloads or IVE restarts in between, the move finishes the next time the tab opens. Where the tab cannot continue by itself, because you already typed in it, the conversation already runs somewhere else or the command did not reach the shell, it shows the command with a button to copy it instead of leaving an empty shell.

Handing a tab out waits for Terminal. The session only leaves IVE once Terminal reports which process runs it and the agent is still running a moment later. Until then the tab shows that it is on its way and cannot be closed or typed into. If Terminal does not take it over, the session stays in IVE and says why.

A shell that was started with a start file or an option, as editors open their terminals (bash --init-file, -o vi, fish -C), now counts as waiting at its prompt and can be moved. Codex tools that are not conversations, such as codex execpolicy, are no longer taken for one.

In the pipeline editor (Cmd+Shift+L), Escape goes back one step at a time: it closes an open dialog, leaves a text field, cancels an arrow you are drawing, clears the selection, returns from a pipeline to the list and only then closes the editor. If the pipeline has unsaved changes, IVE asks whether to save or discard them. Arrows are easier to click. A selected arrow shows a handle you can drag to route it around other steps, the route is saved with the pipeline, and a double-click on the handle puts the arrow back. Arrows that point backwards no longer loop at their ends.

Also fixed: closing a tab goes to the next tab of the strip, and the pop-up for sessions that need you no longer covers the terminal's buttons.

IVE 1.0.43 was not published on its own. Its changes are part of this release.
