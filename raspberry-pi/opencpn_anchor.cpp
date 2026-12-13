// Bridge for native charts, GPS telemetry and Anchor Watch in OpenCPN 5.10.2.
#include <wx/aui/aui.h>
#include <wx/datetime.h>
#include <wx/eventfilter.h>
#include <wx/string.h>

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fcntl.h>
#include <limits>
#include <memory>
#include <optional>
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
    void CreateCanvasLayout(bool);
    void UpdateCanvasConfigDescriptors();
    bool DoChartUpdate();
};
class OCPN_AUIManager : public wxAuiManager {
public:
    wxAuiDockInfo *FindDock(wxAuiPaneInfo &);
    void SetDockSize(wxAuiDockInfo *, int);
};
class ChartCanvas {
public:
    void CreateMUIBar();
    void ReloadVP(bool);
    void ZoomCanvasSimple(double);
    void StartRoute();
    void FinishRoute();
};

extern wxWindow *GetCanvasByIndex(int);
extern bool AddSingleWaypoint(PlugIn_Waypoint *, bool);
extern std::unique_ptr<PlugIn_Waypoint> GetWaypoint_Plugin(const wxString &);
extern WayPointman *pWayPointMan;
extern MyFrame *gFrame;
extern OCPN_AUIManager *g_pauimgr;
extern RoutePoint *pAnchorWatchPoint1, *pAnchorWatchPoint2;
extern wxString g_AW1GUID;
extern bool bGPSValid, AnchorAlertOn1, g_brouteCreating;
extern double gLat, gLon, gSog, gCog;
extern int g_nAWMax, g_canvasConfig;
extern "C" unsigned int g_timeout_add(unsigned int, int (*)(void *), void *);

namespace {
constexpr char prefix[] = "boucan-anchor-";
int channel = -1;
bool drew_route = false;
bool initialized_split = false;
bool layout_refresh_pending = false;
wxSize layout_size;
using WatchClock = std::chrono::steady_clock;
constexpr auto gps_grace = std::chrono::seconds(60);
std::optional<WatchClock::time_point> fix_lost_at;
wxString suspended_watch;
bool last_fix_alarm = false;

bool owns_watch()
{
    return g_AW1GUID.StartsWith(prefix)
        && (pAnchorWatchPoint1 || (!suspended_watch.empty() && suspended_watch == g_AW1GUID));
}

bool valid_fix()
{
    return bGPSValid && std::isfinite(gLat) && std::abs(gLat) <= 90
        && std::isfinite(gLon) && std::abs(gLon) <= 180;
}

void restore_watch()
{
    if (!suspended_watch.empty() && suspended_watch == g_AW1GUID
            && !pAnchorWatchPoint1 && pWayPointMan) {
        pAnchorWatchPoint1 = pWayPointMan->FindRoutePointByGUID(suspended_watch);
        if (!pAnchorWatchPoint1)
            g_AW1GUID.Clear();
    }
    suspended_watch.Clear();
}

bool loss_alarm_due(WatchClock::time_point now)
{
    return fix_lost_at && now - *fix_lost_at >= gps_grace;
}

void update_watch(WatchClock::time_point now)
{
    if (!owns_watch()) {
        suspended_watch.Clear();
        fix_lost_at.reset();
        last_fix_alarm = false;
        return;
    }
    if (valid_fix()) {
        if (fix_lost_at) {
            restore_watch();
            AnchorAlertOn1 = last_fix_alarm;
            fix_lost_at.reset();
        } else {
            last_fix_alarm = AnchorAlertOn1;
        }
        return;
    }
    if (!fix_lost_at)
        fix_lost_at = now;
    if (last_fix_alarm || loss_alarm_due(now) || pAnchorWatchPoint2) {
        restore_watch();
        if (pAnchorWatchPoint1 && (last_fix_alarm || loss_alarm_due(now)))
            AnchorAlertOn1 = true;
    } else if (pAnchorWatchPoint1) {
        // The native frame timer bypasses the radius check when GPS is lost.
        // Keep the GUID and mark, but suspend this slot during the grace period.
        suspended_watch = g_AW1GUID;
        pAnchorWatchPoint1 = nullptr;
        AnchorAlertOn1 = false;
    }
}

class AnchorEventFilter : public wxEventFilter {
public:
    int FilterEvent(wxEvent &event) override
    {
        if (event.GetEventType() == wxEVT_TIMER || event.GetEventType() == wxEVT_PAINT)
            update_watch(WatchClock::now());
        return Event_Skip;
    }
};

void reply(const char *message)
{
    send(channel, message, std::char_traits<char>::length(message), MSG_DONTWAIT | MSG_NOSIGNAL);
}

void status()
{
    const auto now = WatchClock::now();
    update_watch(now);
    const bool fix = valid_fix();
    long radius = 0;
    const char *state = "idle";
    if (owns_watch()) {
        auto point = GetWaypoint_Plugin(g_AW1GUID);
        if (point) {
            long configured = 0;
            if (point->m_MarkName.ToLong(&configured) && configured >= 5)
                radius = configured > g_nAWMax ? g_nAWMax : configured;
        }
        state = (fix ? AnchorAlertOn1 : last_fix_alarm || loss_alarm_due(now)) ? "alarm" : "armed";
    } else if (pAnchorWatchPoint1 || pAnchorWatchPoint2) {
        state = "external";
    }
    char message[128];
    const double missing = std::numeric_limits<double>::quiet_NaN();
    std::snprintf(message, sizeof message, "STATE %u %s %ld %.6f %.6f %u %.6f %.6f",
                  fix ? 1u : 0u, state, radius, fix && gSog >= 0 ? gSog : missing,
                  fix && gCog >= 0 && gCog <= 360 ? gCog : missing, drew_route && g_brouteCreating ? 1u : 0u,
                  fix ? gLat : missing, fix ? gLon : missing);
    reply(message);
}

int refresh_layout(void *)
{
    layout_refresh_pending = false;
    auto *frame = g_pauimgr ? g_pauimgr->GetManagedWindow() : nullptr;
    if (!gFrame || !frame || frame->IsBeingDeleted())
        return 0;
    // Canvas layout changes purge the chart cache. Rebuild the chart selection and
    // viewport after GTK has resized the embedded panes.
    gFrame->DoChartUpdate();
    for (int i = 0; i <= g_canvasConfig; ++i) {
        if (auto *canvas = GetCanvasByIndex(i))
            reinterpret_cast<ChartCanvas *>(canvas)->ReloadVP(false);
    }
    gFrame->RefreshAllCanvas(false);
    return 0;
}

void layout(int split)
{
    auto *frame = g_pauimgr ? g_pauimgr->GetManagedWindow() : nullptr;
    if (!gFrame || !frame || !GetCanvasByIndex(0))
        return;
    const wxSize size = frame->GetClientSize();
    bool refresh = size != layout_size;
    layout_size = size;
    if (g_canvasConfig != split && !g_brouteCreating) {
        gFrame->UpdateCanvasConfigDescriptors();
        g_canvasConfig = split;
        gFrame->CreateCanvasLayout(true);
        g_pauimgr->Update();
        frame->SendSizeEvent(wxSEND_EVENT_POST);
        for (int i = 0; i <= split; ++i)
            reinterpret_cast<ChartCanvas *>(GetCanvasByIndex(i))->CreateMUIBar();
        refresh = true;
    }
    int left_width = 0;
    if (g_canvasConfig == 1) {
        wxWindow *right = GetCanvasByIndex(1);
        auto &pane = g_pauimgr->GetPane(right);
        const int width = size.x;
        if (width > 0 && pane.IsOk()) {
            const int target = width / 3;
            if (auto *dock = g_pauimgr->FindDock(pane); dock && dock->size != target) {
                g_pauimgr->SetDockSize(dock, target);
                refresh = true;
            }
        }
        if (!initialized_split && right->GetSize().x > 0) {
            reinterpret_cast<ChartCanvas *>(right)->ZoomCanvasSimple(0.5);
            initialized_split = true;
        }
        left_width = GetCanvasByIndex(0)->GetSize().x;
    }
    if (refresh && !layout_refresh_pending) {
        layout_refresh_pending = true;
        g_timeout_add(120, refresh_layout, nullptr);
    }
    char message[64];
    std::snprintf(message, sizeof message, "LAYOUT %d %d", g_canvasConfig, left_width);
    reply(message);
}

void route()
{
    if (g_canvasConfig != 1)
        return;
    auto *canvas = reinterpret_cast<ChartCanvas *>(GetCanvasByIndex(1));
    if (!canvas)
        return;
    if (drew_route && g_brouteCreating)
        canvas->FinishRoute();
    else if (!g_brouteCreating) {
        canvas->StartRoute();
        drew_route = true;
    }
    if (!g_brouteCreating)
        drew_route = false;
    status();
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
    if (owns_watch() || pAnchorWatchPoint1 || pAnchorWatchPoint2) {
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
    static AnchorEventFilter alarm_filter;
    static bool filtering = false;
    if (!filtering) {
        wxEvtHandler::AddFilter(&alarm_filter);
        filtering = true;
    }
    update_watch(WatchClock::now());
    char command[64] = {};
    auto count = recv(channel, command, sizeof command - 1, MSG_DONTWAIT);
    if (count == 0) {
        restore_watch();
        wxEvtHandler::RemoveFilter(&alarm_filter);
        return 0;
    }
    if (count < 0)
        return 1;
    const std::string_view input(command, count);
    if (input == "status") {
        status();
    } else if (input == "layout 1" || input == "layout 0") {
        layout(input.back() == '1' ? 1 : 0);
    } else if (input == "route") {
        route();
    } else if (input.starts_with("arm ")) {
        arm(command + 4);
    } else if (input == "stop" && owns_watch()) {
        pAnchorWatchPoint1 = nullptr;
        g_AW1GUID.Clear();
        AnchorAlertOn1 = false;
        suspended_watch.Clear();
        fix_lost_at.reset();
        last_fix_alarm = false;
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
