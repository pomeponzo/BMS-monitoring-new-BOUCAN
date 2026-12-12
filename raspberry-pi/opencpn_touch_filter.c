#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>

/* GTK 3's GdkEvent is opaque here. Resolve its public accessors at runtime. */
typedef void (*event_handler)(void *event, void *data);
typedef void (*destroy_handler)(void *data);
typedef void (*set_handler)(event_handler, void *, destroy_handler);
typedef void (*signal_callback)(void);
typedef unsigned long (*connect_signal)(void *, const char *, signal_callback, void *, void *, int);
enum { GDK_BUTTON_RELEASE = 7 };

struct handler {
    event_handler call;
    void *data;
    destroy_handler destroy;
    int drop_right_release;
};

static const uint64_t *blocked_until;
static int (*event_button)(const void *, unsigned int *);
static int (*event_type)(const void *);
static void (*stop_signal)(void *, const char *);

static void connect_state(void)
{
    const char *fd_text = getenv("BOUCAN_PINCH_FD");
    if (!fd_text)
        return;
    char *end;
    errno = 0;
    long fd = strtol(fd_text, &end, 10);
    if (errno || end == fd_text || *end || fd < 3 || fd > INT_MAX)
        return;
    struct stat info;
    if (fstat((int)fd, &info) || !S_ISREG(info.st_mode) || info.st_size < (off_t)sizeof(uint64_t))
        return;
    void *mapped = mmap(NULL, sizeof(uint64_t), PROT_READ, MAP_SHARED, (int)fd, 0);
    if (mapped != MAP_FAILED)
        blocked_until = mapped;
}

static int pinch_active(void)
{
    struct timespec now;
    if (!blocked_until || clock_gettime(CLOCK_MONOTONIC, &now))
        return 0;
    uint64_t current = (uint64_t)now.tv_sec * 1000000000 + (uint64_t)now.tv_nsec;
    uint64_t deadline = __atomic_load_n(blocked_until, __ATOMIC_RELAXED);
    return deadline > current && deadline - current <= 4000000000;
}

static void filter_long_press(void *gesture, double x, double y, void *data)
{
    (void)x;
    (void)y;
    (void)data;
    if (pinch_active())
        stop_signal(gesture, "pressed");
}

void *gtk_gesture_long_press_new(void *widget)
{
    static void *(*create_gesture)(void *);
    static connect_signal connect;
    if (!create_gesture) {
        create_gesture = dlsym(RTLD_NEXT, "gtk_gesture_long_press_new");
        connect = dlsym(RTLD_NEXT, "g_signal_connect_data");
        stop_signal = dlsym(RTLD_NEXT, "g_signal_stop_emission_by_name");
    }
    if (!create_gesture)
        return NULL;
    void *gesture = create_gesture(widget);
    if (!blocked_until)
        connect_state();
    if (gesture && blocked_until && connect && stop_signal) {
        /* wxGTK translates this signal into wxEVT_LONG_PRESS before OpenCPN
           turns it into a right-click on left-button release. */
        connect(gesture, "pressed", (signal_callback)filter_long_press, NULL, NULL, 0);
    }
    return gesture;
}

static void filter_event(void *event, void *data)
{
    struct handler *target = data;
    unsigned int button;
    if (event_button(event, &button) && button == 3) {
        if (event_type(event) == GDK_BUTTON_RELEASE) {
            int suppressed = target->drop_right_release;
            target->drop_right_release = 0;
            if (suppressed || pinch_active())
                return;
        } else if (pinch_active()) {
            target->drop_right_release = 1;
            return;
        } else {
            target->drop_right_release = 0;
        }
    }
    target->call(event, target->data);
}

static void free_handler(void *data)
{
    struct handler *target = data;
    if (target->destroy)
        target->destroy(target->data);
    free(target);
}

void gdk_event_handler_set(event_handler handler, void *data, destroy_handler destroy)
{
    static set_handler original;
    if (!original) {
        original = (set_handler)dlsym(RTLD_NEXT, "gdk_event_handler_set");
        event_button = dlsym(RTLD_NEXT, "gdk_event_get_button");
        event_type = dlsym(RTLD_NEXT, "gdk_event_get_event_type");
        if (!blocked_until)
            connect_state();
    }
    if (!original)
        return;
    if (handler && blocked_until && event_button && event_type) {
        struct handler *target = malloc(sizeof(*target));
        if (target) {
            *target = (struct handler){handler, data, destroy, 0};
            original(filter_event, target, free_handler);
            return;
        }
    }
    original(handler, data, destroy);
}
