// IVE resident HID helper.
//
// The pinned ipb helper is one-shot: every tap starts two processes, opens two
// service sockets and waits a fixed time before each exit. This wrapper keeps
// one process and its UniversalHID service connection per device and answers
// line-delimited JSON requests. It adds no input primitive of its own: every
// report is sent by the unchanged functions of the pinned action_sender.m, with
// the same order and delays as `ipb tap|swipe|key|text|home`.
//
//   ive-hid-resident serve <CoreDevice UUID>     requests on stdin, replies on stdout
//   ive-hid-resident --protocol                  prints the protocol version
//   ive-hid-resident --selftest                  host-side load and capture check; no device
//
// Request:  {"id":1,"op":"tap","x":0.5,"y":0.5}
//           op: probe | tap | swipe | key | paste | home | quit
//           (probe checks the connection and sends no input)
// Replies:  {"event":"ready","protocol":1}                 once, after start
//           {"id":1,"event":"dispatching"}                 written before the first report
//           {"id":1,"ok":true,"connect_ms":..,"probe_ms":..,"send_ms":..}
//           {"id":1,"ok":false,"stage":"connect|probe|request|dispatch","code":"..","sent":false|true}
//
// The caller may use another transport only when no "dispatching" line was
// written for the request. After that line the outcome is the reply, or
// unknown if the process ended first; this helper never repeats a report.
//
// Every request first asks the device for its connected HID descriptors on the
// kept connection. That answer proves the connection is alive now and gives
// the touchscreen and keyboard service ids for this request; a kept connection
// that fails the check is replaced once before anything is sent. The Home
// button has no such query, so it opens its own service socket per press, as
// `ipb home` does.
//
// A connection is kept only for a short time after its last verified use
// ("keep_ms" in the request, 8 s by default): the CoreDevice tunnel under it is
// a lease that lapses about 10 s after the last devicectl call, and service
// socket traffic does not renew it (see the pinned bin/ipb). A caller that
// holds the tunnel open may ask for longer.
//
// Bounds: a watchdog per request (exit 5), a shorter one while a kept
// connection is being checked (exit 6), an idle exit, a request budget per
// connection and per process, and exit when stdin closes. Both watchdog exits
// during the check happen before the "dispatching" line.
#define main ipb_oneshot_main
#include "action_sender.m"
#undef main

#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <time.h>

enum {
    IVE_PROTOCOL = 1,
    IVE_REQUEST_TIMEOUT_S = 12,   // same bound the one-shot helper runs under
    IVE_KEPT_CHECK_TIMEOUT_S = 3, // a kept connection must answer its check this fast
    IVE_KEEP_DEFAULT_MS = 8000,   // below the tunnel lease of about 10 s
    IVE_KEEP_MAX_MS = 120000,
    IVE_IDLE_DEFAULT_S = 90,
    IVE_LINK_REQUESTS = 32,       // requests per kept connection before it is replaced
    IVE_PROCESS_REQUESTS = 400,   // after this the reply asks the caller to restart the helper
    IVE_FLUSH_MS = 700,           // one-shot HIDCTL_WAIT_MS: time a connection stays open after its last report
    IVE_LINE_MAX = 4096,
};

static const char *const IVE_ACTION = "com.apple.coredevice.action.createservicesocket";
static const char *const IVE_UHID_FEATURE = "com.apple.coredevice.feature.remote.universalhidservice";
static const char *const IVE_BUTTON_FEATURE = "com.apple.coredevice.feature.remote.hid.button";

typedef struct {
    const char *feature;
    xpc_remote_connection_t remote;
    int fd;
    _Atomic int error;
    unsigned requests;
    uint64_t last_send_ns;
    uint64_t verified_ns;  // last time the device answered on this connection
} ive_link;

static ive_link g_uhid = {.fd = -1};
static ive_link g_button = {.fd = -1};
static xpc_connection_t g_service = NULL;
static const char *g_device = NULL;
static int g_reply_fd = -1;
static unsigned g_served = 0;

static uint64_t now_ns(void) {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
}

static double elapsed_ms(uint64_t since) {
    return (double)(now_ns() - since) / 1e6;
}

static void reply_line(NSString *line) {
    NSData *data = [[line stringByAppendingString:@"\n"] dataUsingEncoding:NSUTF8StringEncoding];
    const char *bytes = data.bytes;
    size_t left = data.length;
    while (left > 0) {
        ssize_t written = write(g_reply_fd, bytes, left);
        if (written < 0) {
            if (errno == EINTR) continue;
            _exit(0);  // The caller is gone.
        }
        bytes += written;
        left -= (size_t)written;
    }
}

static void reply_failure(long long request_id, const char *stage, const char *code, bool sent) {
    reply_line([NSString stringWithFormat:@"{\"id\":%lld,\"ok\":false,\"stage\":\"%s\",\"code\":\"%s\",\"sent\":%s}",
                request_id, stage, code, sent ? "true" : "false"]);
}

static volatile sig_atomic_t g_watchdog_exit = 5;

static void ive_watchdog(int signo) {
    (void)signo;
    _exit(g_watchdog_exit);
}

static void close_link(ive_link *link) {
    if (!link->remote) {
        return;
    }
    // Asynchronously sent reports need the connection for a moment; the
    // one-shot helper waits HIDCTL_WAIT_MS before it cancels for the same reason.
    if (link->last_send_ns) {
        double since = elapsed_ms(link->last_send_ns);
        if (since < IVE_FLUSH_MS) {
            usleep((useconds_t)((IVE_FLUSH_MS - since) * 1000.0));
        }
    }
    xpc_remote_connection_cancel(link->remote);
    close(link->fd);
    link->remote = NULL;
    link->fd = -1;
    link->error = 0;
    link->requests = 0;
    link->last_send_ns = 0;
    link->verified_ns = 0;
}

// Same createservicesocket request as the pinned helper's main(). Returns NULL
// on success, otherwise a short code; nothing has reached the device then.
static const char *open_link(ive_link *link, const char *feature) {
    uuid_t invocation;
    uuid_generate(invocation);
    char invocation_string[37];
    uuid_unparse_upper(invocation, invocation_string);

    xpc_object_t input = xpc_dictionary_create_empty();
    xpc_dictionary_set_string(input, "featureIdentifier", feature);
    xpc_object_t msg = xpc_dictionary_create_empty();
    xpc_dictionary_set_string(msg, "CoreDevice.actionIdentifier", IVE_ACTION);
    xpc_dictionary_set_string(msg, "CoreDevice.deviceIdentifier", g_device);
    xpc_object_t version = xpc_dictionary_create_empty();
    xpc_object_t components = xpc_array_create_empty();
    xpc_object_t major = xpc_uint64_create(636), minor = xpc_uint64_create(3);
    xpc_array_append_value(components, major);
    xpc_array_append_value(components, minor);
    xpc_dictionary_set_value(version, "components", components);
    xpc_dictionary_set_int64(version, "originalComponentsCount", 2);
    xpc_dictionary_set_string(version, "stringValue", "636.3");
    xpc_dictionary_set_value(msg, "CoreDevice.coreDeviceVersion", version);
    xpc_dictionary_set_int64(msg, "CoreDevice.CoreDeviceDDIProtocolVersion", 1);
    xpc_dictionary_set_string(msg, "CoreDevice.invocationIdentifier", invocation_string);
    xpc_dictionary_set_value(msg, "CoreDevice.input", input);

    xpc_object_t reply = xpc_connection_send_message_with_reply_sync(g_service, msg);
    xpc_release(major);
    xpc_release(minor);
    xpc_release(components);
    xpc_release(version);
    xpc_release(input);
    xpc_release(msg);

    const char *failure = NULL;
    xpc_object_t output = reply ? xpc_dictionary_get_dictionary(reply, "CoreDevice.output") : NULL;
    if (!output) {
        failure = report_service_socket_error(reply) == HIDCTL_EXIT_TUNNEL ? "tunnel_down" : "socket_refused";
    } else {
        int fd = xpc_dictionary_dup_fd(output, "fileDescriptor");
        uint64_t version_flags = xpc_dictionary_get_uint64(output, "remoteXPCVersionFlags");
        if (fd < 0) {
            failure = "no_service_socket";
        } else {
            dispatch_queue_t queue = dispatch_queue_create("ive-hid-remote", DISPATCH_QUEUE_SERIAL);
            xpc_remote_connection_t remote = xpc_remote_connection_create_with_connected_fd(fd, queue, version_flags, 0);
            if (!remote) {
                close(fd);
                failure = "remote_connection_failed";
            } else {
                link->error = 0;
                xpc_remote_connection_set_event_handler(remote, ^(xpc_object_t event) {
                    if (event && xpc_get_type(event) == XPC_TYPE_ERROR) {
                        link->error = 1;
                    }
                });
                xpc_remote_connection_activate(remote);
                link->feature = feature;
                link->remote = remote;
                link->fd = fd;
                link->requests = 0;
                link->last_send_ns = 0;
                link->verified_ns = 0;
            }
        }
    }
    if (reply) xpc_release(reply);
    return failure;
}

// First "connectedDescriptor[..]" line holding `pattern`, exactly as the
// wrapper's resolve_service_id reads the same output. False if absent or unparsable.
static bool descriptor_service_id(const char *text, const char *pattern, uint64_t *service_id) {
    const char *line = text;
    while (line && *line) {
        const char *end = strchr(line, '\n');
        size_t length = end ? (size_t)(end - line) : strlen(line);
        if (length < IVE_LINE_MAX && strncmp(line, "connectedDescriptor[", 20) == 0) {
            char copy[IVE_LINE_MAX];
            memcpy(copy, line, length);
            copy[length] = '\0';
            if (strstr(copy, pattern)) {
                char *cursor = copy, *field;
                while ((field = strsep(&cursor, " \t")) != NULL) {
                    if (strncmp(field, "serviceID:", 10) == 0) {
                        return parse_u64_literal(field + 10, service_id);
                    }
                }
                return false;
            }
        }
        line = end ? end + 1 : NULL;
    }
    return false;
}

// The pinned glue reports through Swift's print(). Run `work` with stdout
// pointed at an unlinked file and return what it printed (caller frees).
static char *capture_stdout(int (^work)(void), int *result) {
    const char *folder = getenv("TMPDIR");
    char path[PATH_MAX];
    snprintf(path, sizeof(path), "%s/ive-hid-XXXXXX", folder && folder[0] ? folder : "/tmp");
    int capture = mkstemp(path);
    if (capture < 0) {
        return NULL;
    }
    unlink(path);
    fflush(stdout);
    int saved = dup(STDOUT_FILENO);
    if (saved < 0 || dup2(capture, STDOUT_FILENO) < 0) {
        if (saved >= 0) close(saved);
        close(capture);
        return NULL;
    }
    *result = work();
    fflush(stdout);
    dup2(saved, STDOUT_FILENO);
    close(saved);

    char *text = NULL;
    off_t size = lseek(capture, 0, SEEK_END);
    if (size > 0 && size < 1024 * 1024) {
        text = calloc((size_t)size + 1, 1);
        if (text && pread(capture, text, (size_t)size, 0) != size) {
            free(text);
            text = NULL;
        }
    }
    close(capture);
    return text;
}

// Ask the device for its connected HID descriptors on the kept connection.
// A usable answer proves the connection works now and names the services.
static bool probe_services(uint64_t *touchscreen, bool *has_touchscreen, uint64_t *keyboard, bool *has_keyboard) {
    *has_touchscreen = *has_keyboard = false;
    if (!coredevice_print_connected_descriptors_async_raw) {
        return false;
    }
    int result = 1;
    char *text = capture_stdout(^{
        return (int)coredevice_print_connected_descriptors_async_raw(g_uhid.remote);
    }, &result);
    bool ok = text && result == 0 && !g_uhid.error;
    if (ok) {
        *has_touchscreen = descriptor_service_id(text, "string:\"CoreDevice touchscreen(", touchscreen);
        *has_keyboard = descriptor_service_id(text, "string:\"CoreDevice keyboard\"", keyboard);
    }
    free(text);
    return ok;
}

static bool number_in(NSDictionary *request, NSString *key, double low, double high, double *value) {
    id raw = request[key];
    if (![raw isKindOfClass:[NSNumber class]] || strcmp([raw objCType], @encode(BOOL)) == 0 ||
        strcmp([raw objCType], @encode(char)) == 0) {
        return false;
    }
    double number = [raw doubleValue];
    if (!(number >= low && number <= high)) {
        return false;
    }
    *value = number;
    return true;
}

static void handle_request(NSDictionary *request) {
    id raw_id = request[@"id"];
    NSString *op = request[@"op"];
    if (![raw_id isKindOfClass:[NSNumber class]] || ![op isKindOfClass:[NSString class]]) {
        reply_failure(-1, "request", "bad_request", false);
        return;
    }
    long long request_id = [raw_id longLongValue];

    if ([op isEqualToString:@"quit"]) {
        close_link(&g_uhid);
        close_link(&g_button);
        reply_line([NSString stringWithFormat:@"{\"id\":%lld,\"ok\":true}", request_id]);
        exit(0);
    }

    bool is_probe = [op isEqualToString:@"probe"], is_tap = [op isEqualToString:@"tap"];
    bool is_swipe = [op isEqualToString:@"swipe"], is_key = [op isEqualToString:@"key"];
    bool is_paste = [op isEqualToString:@"paste"], is_home = [op isEqualToString:@"home"];
    double x1 = 0, y1 = 0, x2 = 0, y2 = 0, duration = 0.3, usage = 0, keep_ms = IVE_KEEP_DEFAULT_MS;
    bool valid = is_probe || is_paste || is_home;
    if (is_tap) {
        valid = number_in(request, @"x", 0, 1, &x1) && number_in(request, @"y", 0, 1, &y1);
    } else if (is_swipe) {
        valid = number_in(request, @"x1", 0, 1, &x1) && number_in(request, @"y1", 0, 1, &y1) &&
                number_in(request, @"x2", 0, 1, &x2) && number_in(request, @"y2", 0, 1, &y2) &&
                number_in(request, @"duration", 0.1, 2, &duration);
    } else if (is_key) {
        // enter, escape, backspace, tab: the only keys the hub may send.
        valid = number_in(request, @"usage", 0x28, 0x2b, &usage) && usage == (double)(unsigned)usage;
    }
    if (request[@"keep_ms"] && !number_in(request, @"keep_ms", 0, IVE_KEEP_MAX_MS, &keep_ms)) {
        valid = false;
    }
    if (!valid) {
        reply_failure(request_id, "request", "bad_request", false);
        return;
    }

    unsigned request_timeout = IVE_REQUEST_TIMEOUT_S + (is_swipe ? 3 : 0);
    uint64_t request_started = now_ns();
    g_watchdog_exit = 5;
    alarm(request_timeout);
    double connect_ms = 0, probe_ms = 0;
    bool reconnected = false;
    uint64_t touchscreen = 0, keyboard = 0;
    ive_link *link = is_home ? &g_button : &g_uhid;

    if (is_home) {
        if (!coredevice_send_hid_button_custom) {
            alarm(0);
            reply_failure(request_id, "connect", "not_linked", false);
            return;
        }
        uint64_t started = now_ns();
        close_link(&g_button);
        const char *failure = open_link(&g_button, IVE_BUTTON_FEATURE);
        connect_ms = elapsed_ms(started);
        if (failure) {
            alarm(0);
            reply_failure(request_id, "connect", failure, false);
            return;
        }
        reconnected = true;
    } else {
        bool needs_touch = is_tap || is_swipe, needs_keyboard = is_key || is_paste;
        if (!coredevice_send_universalhid_hid_report || !uhid_make_digitizer_hid_report ||
            !uhid_make_keyboard_hid_report || !uhid_make_keyboard_pair_hid_report) {
            alarm(0);
            reply_failure(request_id, "connect", "not_linked", false);
            return;
        }
        bool verified = false, has_touchscreen = false, has_keyboard = false;
        const char *failure = "probe_failed", *stage = "probe";
        for (int attempt = 0; attempt < 2 && !verified; attempt++) {
            bool kept = g_uhid.remote && !g_uhid.error && g_uhid.requests < IVE_LINK_REQUESTS &&
                        g_uhid.verified_ns && elapsed_ms(g_uhid.verified_ns) < keep_ms;
            if (!kept) {
                uint64_t started = now_ns();
                close_link(&g_uhid);
                const char *refused = open_link(&g_uhid, IVE_UHID_FEATURE);
                connect_ms += elapsed_ms(started);
                if (refused) {
                    failure = refused;
                    stage = "connect";
                    break;
                }
                reconnected = true;
            }
            uint64_t started = now_ns();
            if (kept) {
                // A kept connection that lost its tunnel may never answer. Leave quickly,
                // before anything is sent, so the caller can use another transport.
                g_watchdog_exit = 6;
                alarm(IVE_KEPT_CHECK_TIMEOUT_S);
            }
            bool answered = probe_services(&touchscreen, &has_touchscreen, &keyboard, &has_keyboard);
            if (kept) {
                double used_s = elapsed_ms(request_started) / 1000.0;
                g_watchdog_exit = 5;
                alarm(used_s + 1 < request_timeout ? request_timeout - (unsigned)used_s : 1);
            }
            probe_ms += elapsed_ms(started);
            verified = answered && (!needs_touch || has_touchscreen) && (!needs_keyboard || has_keyboard);
            if (!verified) {
                failure = answered ? "no_service" : "probe_failed";
                stage = "probe";
                // This request sent nothing on it. A kept connection gets one replacement.
                close_link(&g_uhid);
                if (!kept) {
                    break;
                }
            }
        }
        if (!verified) {
            alarm(0);
            reply_failure(request_id, stage, failure, false);
            return;
        }
        g_uhid.requests++;
        g_uhid.verified_ns = now_ns();
        if (is_probe) {
            alarm(0);
            reply_line([NSString stringWithFormat:
                @"{\"id\":%lld,\"ok\":true,\"connect_ms\":%.1f,\"probe_ms\":%.1f,\"reconnected\":%s,\"touchscreen\":%s,\"keyboard\":%s}",
                request_id, connect_ms, probe_ms, reconnected ? "true" : "false",
                has_touchscreen ? "true" : "false", has_keyboard ? "true" : "false"]);
            return;
        }
    }

    // From here on a report may reach the device: the caller must not use
    // another transport for this request any more.
    reply_line([NSString stringWithFormat:@"{\"id\":%lld,\"event\":\"dispatching\"}", request_id]);
    int failures_before = g_failures;
    uint64_t send_started = now_ns();
    if (is_tap) {
        send_coredevice_hid_tap(g_uhid.remote, touchscreen, x1, y1);
    } else if (is_swipe) {
        send_coredevice_hid_swipe(g_uhid.remote, touchscreen, x1, y1, x2, y2, (useconds_t)(duration * 1000000.0), 0);
    } else if (is_key) {
        send_coredevice_keyboard_key(g_uhid.remote, keyboard, (uint32_t)usage, 80000);
    } else if (is_paste) {
        send_coredevice_paste(g_uhid.remote, keyboard, false);
    } else {
        send_coredevice_button_click(g_button.remote, 0x0c, 0x40, 80000);
    }
    link->last_send_ns = now_ns();
    link->verified_ns = link->last_send_ns;
    double send_ms = elapsed_ms(send_started);
    alarm(0);
    g_served++;

    if (g_failures != failures_before || link->error) {
        // Part of the gesture may have arrived. Drop the connection; never resend.
        close_link(link);
        reply_failure(request_id, "dispatch", "send_failed", true);
        return;
    }
    reply_line([NSString stringWithFormat:
        @"{\"id\":%lld,\"ok\":true,\"connect_ms\":%.1f,\"probe_ms\":%.1f,\"send_ms\":%.1f,\"reconnected\":%s,\"recycle\":%s}",
        request_id, connect_ms, probe_ms, send_ms, reconnected ? "true" : "false",
        g_served >= IVE_PROCESS_REQUESTS ? "true" : "false"]);
}

int main(int argc, const char *argv[]) {
    if (argc == 2 && strcmp(argv[1], "--protocol") == 0) {
        printf("%d\n", IVE_PROTOCOL);
        return 0;
    }
    if (argc == 2 && strcmp(argv[1], "--selftest") == 0) {
        // Host-side only: the glue prints the service ids CoreDevice defines.
        // Proves the binary loads its frameworks and that print() is captured.
        int result = 1;
        char *text = coredevice_print_hid_service_ids ? capture_stdout(^{
            return (int)coredevice_print_hid_service_ids();
        }, &result) : NULL;
        bool ok = text && result == 0 && strstr(text, "mainTouchscreen") && strstr(text, "mainKeyboard");
        free(text);
        printf("{\"selftest\":\"%s\",\"protocol\":%d}\n", ok ? "ok" : "failed", IVE_PROTOCOL);
        return ok ? 0 : 1;
    }
    uuid_t parsed;
    if (argc != 3 || strcmp(argv[1], "serve") != 0 || strlen(argv[2]) != 36 || uuid_parse(argv[2], parsed) != 0) {
        fprintf(stderr, "usage: ive-hid-resident serve <CoreDevice UUID>\n");
        return HIDCTL_EXIT_USAGE;
    }
    g_device = argv[2];

    // Replies get their own descriptor; nothing a library prints can reach them.
    g_reply_fd = dup(STDOUT_FILENO);
    int devnull = open("/dev/null", O_WRONLY);
    if (g_reply_fd < 0 || devnull < 0 || dup2(devnull, STDOUT_FILENO) < 0) {
        return HIDCTL_EXIT_USAGE;
    }
    close(devnull);
    setenv("HIDCTL_QUIET", "1", 1);
    // The wrapper's run_uhid sets this for every UniversalHID call.
    setenv("HIDCTL_MERCURY_SERVICE", "com.apple.coredevice.hid.universal", 1);
    g_quiet = true;
    signal(SIGALRM, ive_watchdog);
    signal(SIGPIPE, SIG_IGN);

    long idle_s = IVE_IDLE_DEFAULT_S;
    const char *idle_env = getenv("IVE_HID_IDLE_S");
    if (idle_env && idle_env[0]) {
        idle_s = strtol(idle_env, NULL, 10);
        if (idle_s < 1 || idle_s > 3600) idle_s = IVE_IDLE_DEFAULT_S;
    }

    @autoreleasepool {
        add_coredevice_registration();
        dispatch_queue_t queue = dispatch_queue_create("ive-hid-service", DISPATCH_QUEUE_SERIAL);
        g_service = xpc_connection_create("com.apple.CoreDevice.CoreDeviceService", queue);
        xpc_connection_set_event_handler(g_service, ^(xpc_object_t event) {
            (void)event;
        });
        xpc_connection_resume(g_service);
        reply_line([NSString stringWithFormat:@"{\"event\":\"ready\",\"protocol\":%d}", IVE_PROTOCOL]);
    }

    char buffer[IVE_LINE_MAX * 2];
    size_t used = 0;
    for (;;) {
        char *newline = memchr(buffer, '\n', used);
        if (!newline) {
            if (used >= IVE_LINE_MAX) {
                reply_failure(-1, "request", "bad_request", false);
                break;
            }
            struct pollfd waiting = {.fd = STDIN_FILENO, .events = POLLIN};
            int ready = poll(&waiting, 1, (int)(idle_s * 1000));
            if (ready < 0 && errno == EINTR) continue;
            if (ready <= 0) break;  // Idle or failed: leave.
            ssize_t count = read(STDIN_FILENO, buffer + used, sizeof(buffer) - used);
            if (count < 0 && errno == EINTR) continue;
            if (count <= 0) break;  // The caller closed stdin.
            used += (size_t)count;
            continue;
        }
        size_t length = (size_t)(newline - buffer);
        @autoreleasepool {
            NSData *line = [NSData dataWithBytes:buffer length:length];
            id request = length ? [NSJSONSerialization JSONObjectWithData:line options:0 error:NULL] : nil;
            if ([request isKindOfClass:[NSDictionary class]]) {
                handle_request(request);
            } else if (length) {
                reply_failure(-1, "request", "bad_request", false);
            }
        }
        used -= length + 1;
        memmove(buffer, newline + 1, used);
    }
    close_link(&g_uhid);
    close_link(&g_button);
    return 0;
}
