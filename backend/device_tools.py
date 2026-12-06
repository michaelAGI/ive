"""Shared MCP contract: same tools for Claude/Codex workers and Commander."""
import json


MAX_ACTIONS = 8  # Mirrors device_hub.MAX_ACTIONS; the hub enforces it.

OBSERVE = ("Get a fresh screenshot and frame_id of your assigned iPhone. Use it for the first look and for recovery; "
    "after device_act, read the screenshot that call returns instead of observing again. Read the image before choosing "
    "coordinates. The image is downscaled: width/height describe the image you receive, device_width/device_height the "
    "real screen; coordinates are fractions 0..1 of the image, so they need no conversion. Pass image_detail=full only "
    "when small text is unreadable. Images expire after 45 seconds and each device_act consumes the frame. Stop if the "
    "visible device state is unexpected.")

ACT = ("Send up to 8 inputs in order against one frame_id and get back ONE fresh screenshot with the next frame_id. "
    "Every call needs the newest frame_id and a unique command_id. "
    "Batch every step whose target you can already see in the current screenshot and that does not depend on a result "
    "you have not seen: actions=[{action, arguments}, ...], for example tap a visible field, type_text, key enter. Send a "
    "step in its own call when its target only appears after an earlier step. A single step may use action+arguments "
    "instead of actions. Execution stops at the first action that fails, is refused or has an unknown outcome; the result "
    "lists every action's state (submitted, not_sent, outcome_unknown, not_run). state=partial means only the first "
    "`completed` actions ran: continue from the returned screenshot with the remaining ones and a new command_id, and "
    "never resend the completed ones. Read the returned image before the next call; do not call device_observe again "
    "unless no image was returned or the screen is still changing. screen_state says what the screenshots showed: "
    "unchanged, changed, stable or timed_out. By default one screenshot is taken, and at most one more if nothing had "
    "changed yet. settle=stable keeps comparing screenshots until two match (bounded by settle_timeout_ms): use it after "
    "opening an app or starting a load. pause_ms (default 400, at most 2000) is the wait between two batched actions; "
    "raise it when the next action needs an animation to finish. Coordinates are fractions 0..1 of the screenshot at any "
    "size; tap/swipe require portrait. arguments: tap={x,y}, swipe={x1,y1,x2,y2,duration?}, type_text={text}, home={}, "
    "key={key: enter|backspace|escape|tab}. Text replaces the iPhone clipboard. submitted, changed and stable do not "
    "prove task success. On outcome_unknown call device_observe and inspect before any new command. A screenshot failure "
    "never authorizes repeating the input. Recorded command_id retries return the saved outcome without executing again "
    "(last 256 commands); never intentionally reuse IDs. observe_after=false is for callers doing their own subsequent "
    "observation. image_detail=full returns the original-size PNG. transport=oneshot forces the per-action helper of "
    "earlier versions and is for diagnosis only. Only perform actions within the user's task; device access does not "
    "authorize unrelated messages, purchases or deletion.")


def build_tools(api_call):
    def call(operation, args, method="POST"):
        value = api_call(method, "/device-hub/" + operation, args if method == "POST" else None)
        if not isinstance(value, dict):
            value = {"error": "Invalid device response"}
        image = value.pop("image_base64", None)
        content = [{"type": "text", "text": json.dumps(value)}]
        if image:
            kind = value.get("mime_type")
            content.append({"type": "image", "data": image,
                            "mimeType": kind if kind in {"image/png", "image/jpeg"} else "image/png"})
        return {"_mcp_content": content, "_mcp_error": bool(value.get("error"))}

    def spec(description, properties, required, handler):
        return {"description": description, "inputSchema": {"type": "object", "properties": properties,
            "required": required, "additionalProperties": False}, "handler": handler}

    identifier = {"type": "string", "description": "Exact device id from device_list; never guess."}
    detail = {"type": "string", "enum": ["standard", "full"],
              "description": "standard: downscaled image (default). full: original-size PNG."}
    action = {"type": "string", "enum": ["tap", "swipe", "type_text", "home", "key"]}
    arguments = {"type": "object", "description": "tap={x,y}, swipe={x1,y1,x2,y2,duration?}, type_text={text}, home={}, key={key}"}
    return {
        "device_list": spec("List iPhones the user assigned to you, setup progress, and the bundled read-only photo duplicate report script. Use that script only on a folder of exported copies explicitly chosen by the user, with the session's normal execution permissions. An open or paired iPhone does not grant control or filesystem access to its photo library.",
            {}, [], lambda args: call("status", {}, "GET")),
        "device_setup": spec("Run the setup the user requested in Devices. Start with check, prepare the bundled helper, pair the chosen iPhone, request developer_mode if needed, then verify a fresh screenshot. Mutating steps start a job; use check with wait_seconds=20 to wait for completion rather than repeatedly polling. Ask the user only for Apple ID/admin prompts, Trust, unlocking or Developer Mode confirmation that Apple requires. Never disable security, install third-party downloads or blindly retry an uncertain step. Ready verifies screen access, not an input effect.",
            {"action": {"type": "string", "enum": ["check", "prepare", "pair", "developer_mode", "verify", "open_xcode"]},
             "device_id": identifier, "wait_seconds": {"type": "number", "minimum": 0, "maximum": 20}}, ["action"], lambda args: call("setup", args)),
        "device_observe": spec(OBSERVE, {"device_id": identifier, "image_detail": detail}, ["device_id"],
            lambda args: call("observe", args)),
        "device_act": spec(ACT,
            {"device_id": identifier, "frame_id": {"type": "string"}, "command_id": {"type": "string"},
             "actions": {"type": "array", "minItems": 1, "maxItems": MAX_ACTIONS,
                         "description": "Ordered inputs for this one frame_id. Use this or action+arguments, not both.",
                         "items": {"type": "object", "properties": {"action": action, "arguments": arguments},
                                   "required": ["action", "arguments"], "additionalProperties": False}},
             "action": action, "arguments": arguments,
             "observe_after": {"type": "boolean", "default": True},
             "settle": {"type": "string", "enum": ["auto", "stable", "once"], "default": "auto"},
             "settle_timeout_ms": {"type": "number", "minimum": 0, "maximum": 8000, "default": 3000},
             "pause_ms": {"type": "number", "minimum": 0, "maximum": 2000, "default": 400},
             "image_detail": detail,
             "transport": {"type": "string", "enum": ["auto", "oneshot"], "default": "auto"}},
            ["device_id", "frame_id", "command_id"], lambda args: call("act", args)),
        "device_release": spec("Stop control of your assigned iPhone and discard its screenshots and permission.",
            {"device_id": identifier}, ["device_id"], lambda args: call("release", args)),
    }
