// Bridge for the native Anchor Watch in the Debian OpenCPN 5.10.2 build.
#include <wx/datetime.h>
#include <wx/string.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fcntl.h>
#include <limits>
#include <memory>
#include <string_view>
#include <sys/socket.h>

// Public PlugIn_Waypoint ABI from OpenCPN 5.10.2 include/ocpn_plugin.h.
class Plugin_HyperlinkList;
class PlugIn_Waypoint {
public:
    PlugIn_Waypoint(double, double, const wxString &, const wxString &, const wxString &);
    ~PlugIn_Waypoint();

    double m_lat, m_lon;
    wxString m_GUID, m_MarkName, m_MarkDescription;
    wxDateTime m_CreateTime;
    bool m_IsVisible;
    wxString m_IconName;
    Plugin_HyperlinkList *m_HyperlinkList;
};

class RoutePoint;
class WayPointman {
public:
    RoutePoint *FindRoutePointByGUID(const wxString &);
};
class MyFrame {
public:
    void RefreshAllCanvas(bool);
};

extern bool AddSingleWaypoint(PlugIn_Waypoint *, bool);
extern std::unique_ptr<PlugIn_Waypoint> GetWaypoint_Plugin(const wxString &);
extern WayPointman *pWayPointMan;
extern MyFrame *gFrame;
extern RoutePoint *pAnchorWatchPoint1, *pAnchorWatchPoint2;
extern wxString g_AW1GUID;
extern bool bGPSValid, AnchorAlertOn1;
extern double gLat, gLon;
extern int g_nAWMax;
extern "C" unsigned int g_timeout_add(unsigned int, int (*)(void *), void *);

namespace {
constexpr char prefix[] = "boucan-anchor-";
int channel = -1;

bool owns_watch()
{
    return pAnchorWatchPoint1 && g_AW1GUID.StartsWith(prefix);
}

bool valid_fix()
{
    return bGPSValid && std::isfinite(gLat) && std::abs(gLat) <= 90
        && std::isfinite(gLon) && std::abs(gLon) <= 180;
}

void reply(const char *message)
{
    send(channel, message, std::char_traits<char>::length(message), MSG_DONTWAIT | MSG_NOSIGNAL);
}

void status()
{
    long radius = 0;
    const char *state = "idle";
    if (owns_watch()) {
        auto point = GetWaypoint_Plugin(g_AW1GUID);
        if (point) {
            long configured = 0;
            if (point->m_MarkName.ToLong(&configured) && configured >= 5)
                radius = configured > g_nAWMax ? g_nAWMax : configured;
        }
        state = AnchorAlertOn1 || !valid_fix() ? "alarm" : "armed";
    } else if (pAnchorWatchPoint1 || pAnchorWatchPoint2) {
        state = "external";
    }
    char message[64];
    std::snprintf(message, sizeof message, "STATE %u %s %ld", valid_fix() ? 1u : 0u, state, radius);
    reply(message);
}

void arm(const char *argument)
{
    char *end;
    long radius = std::strtol(argument, &end, 10);
    if (end == argument || *end || radius < 5 || radius > g_nAWMax) {
        reply("ERROR Radius is outside OpenCPN's allowed range.");
        return;
    }
    if (!gFrame || !pWayPointMan || !valid_fix()) {
        reply("ERROR A valid OpenCPN GPS fix is required.");
        return;
    }
    if (pAnchorWatchPoint1 || pAnchorWatchPoint2) {
        reply("ERROR An OpenCPN anchor watch is already active.");
        return;
    }
    timespec stamp{};
    clock_gettime(CLOCK_REALTIME, &stamp);
    wxString guid = wxString(prefix) + wxString::Format("%lld-%09ld",
                      static_cast<long long>(stamp.tv_sec), stamp.tv_nsec);
    PlugIn_Waypoint mark(gLat, gLon, "anchor", wxString::Format("%ld", radius), guid);
    mark.m_MarkDescription = "Boucan Anchor Watch: boat GPS position when armed";
    if (!AddSingleWaypoint(&mark, true)) {
        reply("ERROR OpenCPN could not create the anchor mark.");
        return;
    }
    RoutePoint *point = pWayPointMan->FindRoutePointByGUID(guid);
    if (!point) {
        reply("ERROR OpenCPN could not verify the anchor mark.");
        return;
    }
    pAnchorWatchPoint1 = point;
    g_AW1GUID = guid;
    AnchorAlertOn1 = false;
    gFrame->RefreshAllCanvas(false);
    status();
}

int poll(void *)
{
    char command[64] = {};
    auto count = recv(channel, command, sizeof command - 1, MSG_DONTWAIT);
    if (count == 0)
        return 0;
    if (count < 0)
        return 1;
    const std::string_view input(command, count);
    if (input == "status") {
        status();
    } else if (input.starts_with("arm ")) {
        arm(command + 4);
    } else if (input == "stop" && owns_watch()) {
        pAnchorWatchPoint1 = nullptr;
        g_AW1GUID.Clear();
        AnchorAlertOn1 = false;
        if (gFrame)
            gFrame->RefreshAllCanvas(false);
        status();
    } else {
        reply("ERROR No Boucan anchor watch to stop.");
    }
    return 1;
}

__attribute__((constructor)) void start()
{
    const char *value = std::getenv("BOUCAN_ANCHOR_FD");
    if (!value)
        return;
    char *end;
    long fd = std::strtol(value, &end, 10);
    if (end != value && !*end && fd >= 3 && fd <= std::numeric_limits<int>::max()) {
        channel = static_cast<int>(fd);
        int flags = fcntl(channel, F_GETFD);
        if (flags >= 0)
            fcntl(channel, F_SETFD, flags | FD_CLOEXEC);
        // OpenCPN's audio and other helpers must not preload this bridge.
        const char *previous = std::getenv("BOUCAN_ORIGINAL_PRELOAD");
        if (previous && *previous)
            setenv("LD_PRELOAD", previous, 1);
        else
            unsetenv("LD_PRELOAD");
        unsetenv("BOUCAN_ORIGINAL_PRELOAD");
        unsetenv("BOUCAN_ANCHOR_FD");
        g_timeout_add(200, poll, nullptr);
    }
}
}
