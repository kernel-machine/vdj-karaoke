// VDJ Karaoke: online source plugin for VirtualDJ.
// Copyright (C) 2026 Luca Giovannesi. Parts (c) 2026 rcsy-px, MIT licence: see THIRD-PARTY.md.
//
// Free software under the GNU GPL version 3, without any warranty: see LICENSE.
// Additional permission under section 7 of the GNU GPL version 3: you may combine this plugin with the
// VirtualDJ plugin SDK and with VirtualDJ, or a modified version of either, and convey the resulting work.
// The source code you must provide does not include the source code of VirtualDJ or of its SDK.
//
// Deliberately thin: it forwards every request to the local service (server.py),
// so browsing rules, conversion and errors can change without rebuilding it.

#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "sdk/vdjOnlineSource.h"
#include <winhttp.h>

#ifndef PLUGIN_VERSION
#define PLUGIN_VERSION "dev"
#endif

namespace {

constexpr wchar_t kHost[] = L"127.0.0.1";
constexpr INTERNET_PORT kPort = 8766;
constexpr int kConnectTimeoutMs = 2000;
constexpr int kListTimeoutMs = 10000;
constexpr int kLoadTimeoutMs = 65000;  // the service answers within 55 seconds
constexpr char kOffline[] = "offline";
constexpr char kOfflineMessage[] = "VDJ Karaoke is not running. Open start.bat, then try again.";

struct Response {
    DWORD status = 0;  // 0: the service could not be reached or did not answer in time
    bool timedOut = false;
    std::string body;
};

class Handle {
public:
    explicit Handle(HINTERNET handle) : handle_(handle) {}
    ~Handle() { if (handle_) WinHttpCloseHandle(handle_); }
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    operator HINTERNET() const { return handle_; }
private:
    HINTERNET handle_;
};

Response Request(const std::wstring& path, int timeoutMs, const std::string* postBody = nullptr)
{
    Response response;
    auto failed = [&response] {
        response.timedOut = GetLastError() == ERROR_WINHTTP_TIMEOUT;
        response.status = 0;
        response.body.clear();
        return response;
    };
    Handle session(WinHttpOpen(L"VdjKaraoke", WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, 0));
    if (!session) return failed();
    WinHttpSetTimeouts(session, kConnectTimeoutMs, kConnectTimeoutMs, timeoutMs, timeoutMs);
    Handle connection(WinHttpConnect(session, kHost, kPort, 0));
    if (!connection) return failed();
    Handle request(WinHttpOpenRequest(connection, postBody ? L"POST" : L"GET", path.c_str(), nullptr, WINHTTP_NO_REFERER, WINHTTP_DEFAULT_ACCEPT_TYPES, 0));
    if (!request) return failed();
    const DWORD size = postBody ? static_cast<DWORD>(postBody->size()) : 0;
    void* data = size ? const_cast<char*>(postBody->data()) : WINHTTP_NO_REQUEST_DATA;
    if (!WinHttpSendRequest(request, L"X-VDJ-Karaoke: 1\r\n", static_cast<DWORD>(-1), data, size, size, 0) || !WinHttpReceiveResponse(request, nullptr))
        return failed();
    DWORD statusSize = sizeof(response.status);
    WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_HEADER_NAME_BY_INDEX, &response.status, &statusSize, WINHTTP_NO_HEADER_INDEX);
    for (;;) {
        DWORD available = 0;
        if (!WinHttpQueryDataAvailable(request, &available)) return failed();
        if (!available) return response;
        std::vector<char> buffer(available);
        DWORD read = 0;
        if (!WinHttpReadData(request, buffer.data(), available, &read)) return failed();
        response.body.append(buffer.data(), read);
    }
}

std::wstring UrlEncode(const char* value)
{
    static constexpr wchar_t hex[] = L"0123456789ABCDEF";
    std::wstring encoded;
    for (const char* p = value ? value : ""; *p; ++p) {
        const unsigned char c = static_cast<unsigned char>(*p);
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~') {
            encoded.push_back(static_cast<wchar_t>(c));
        } else {
            encoded.push_back(L'%');
            encoded.push_back(hex[c >> 4]);
            encoded.push_back(hex[c & 15]);
        }
    }
    return encoded;
}

std::vector<std::string> Split(const std::string& text, char separator)
{
    std::vector<std::string> parts;
    size_t start = 0;
    for (size_t end; (end = text.find(separator, start)) != std::string::npos; start = end + 1)
        parts.push_back(text.substr(start, end - start));
    parts.push_back(text.substr(start));
    return parts;
}

}  // namespace

class VdjKaraoke final : public IVdjPluginOnlineSource {
public:
    HRESULT VDJ_API OnGetPluginInfo(TVdjPluginInfo8* info) override
    {
        info->PluginName = "VDJ Karaoke";
        info->Author = "VDJ Karaoke";
        info->Description = "Plays a MIDI/KAR library as karaoke videos";
        info->Version = PLUGIN_VERSION;
        info->Bitmap = nullptr;
        info->Flags = VDJFLAG_EPHEMERAL;
        return S_OK;
    }

    HRESULT VDJ_API OnSearch(const char* search, IVdjTracksList* tracks) override
    {
        return AddTracks(L"/api/vdj/search?q=" + UrlEncode(search), tracks);
    }

    HRESULT VDJ_API GetFolderList(IVdjSubfoldersList* folders) override
    {
        const Response response = Request(L"/api/vdj/folders", kListTimeoutMs);
        if (response.status != 200) {
            folders->add(kOffline, "Not running: open start.bat");
            return S_OK;
        }
        for (const std::string& line : Split(response.body, '\n')) {
            const auto fields = Split(line, '\t');
            if (fields.size() >= 2) folders->add(fields[0].c_str(), fields[1].c_str());
        }
        return S_OK;
    }

    HRESULT VDJ_API GetFolder(const char* folderId, IVdjTracksList* tracks) override
    {
        const bool known = folderId && *folderId && std::strcmp(folderId, kOffline) != 0;
        return AddTracks(L"/api/vdj/folder/" + UrlEncode(known ? folderId : "all"), tracks);
    }

    HRESULT VDJ_API GetStreamUrl(const char* songId, IVdjString& url, IVdjString& errorMessage) override
    {
        const Response response = Request(L"/api/vdj/stream/" + UrlEncode(songId), kLoadTimeoutMs);
        if (response.status == 200 && !response.body.empty()) {
            url = response.body.c_str();
            return S_OK;
        }
        if (response.timedOut)
            errorMessage = "The conversion is taking too long. Load the song again in a moment.";
        else if (!response.status)
            errorMessage = kOfflineMessage;
        else  // the service explains the problem in plain words
            errorMessage = response.body.empty() ? "The song could not be converted." : response.body.c_str();
        return E_FAIL;
    }

    HRESULT VDJ_API GetContextMenu(const char*, IVdjContextMenu* menu) override
    {
        menu->add("Convert video now");
        menu->add("Rebuild video");
        menu->add("Stop converting");
        return S_OK;
    }

    HRESULT VDJ_API OnContextMenu(const char* songId, size_t index) override
    {
        if (index > 2) return E_FAIL;
        return Post((index == 2 ? L"/api/cancel/" : L"/api/prepare/") + UrlEncode(songId), index == 1 ? "{\"force\":true}" : "{}");
    }

    HRESULT VDJ_API GetFolderContextMenu(const char*, IVdjContextMenu* menu) override
    {
        menu->add("Convert all songs in this folder");
        menu->add("Stop all conversions");
        return S_OK;
    }

    HRESULT VDJ_API OnFolderContextMenu(const char* folderId, size_t index) override
    {
        if (index == 0) return Post(L"/api/prepare?folder=" + UrlEncode(folderId && *folderId ? folderId : "all"), "{}");
        if (index == 1) return Post(L"/api/cancel", "{}");
        return E_FAIL;
    }

private:
    static HRESULT Post(const std::wstring& path, const std::string& body)
    {
        return Request(path, kListTimeoutMs, &body).status == 200 ? S_OK : E_FAIL;
    }

    // Fields: id, title, artist, seconds, comment, is video, is karaoke.
    static HRESULT AddTracks(const std::wstring& path, IVdjTracksList* tracks)
    {
        const Response response = Request(path, kListTimeoutMs);
        if (response.status == 200) {
            for (const std::string& line : Split(response.body, '\n')) {
                const auto f = Split(line, '\t');
                if (f.size() < 7) continue;
                tracks->add(f[0].c_str(), f[1].c_str(), f[2].c_str(), nullptr, "Karaoke", nullptr, f[4].c_str(), nullptr, nullptr,
                            static_cast<float>(std::atof(f[3].c_str())), 0, 0, 0, f[5] == "1", f[6] == "1");
            }
        }
        tracks->finish();
        return response.status == 200 ? S_OK : E_FAIL;
    }
};

HRESULT VDJ_API DllGetClassObject(const GUID& classId, const GUID& interfaceId, void** object)
{
    if (std::memcmp(&classId, &CLSID_VdjPlugin8, sizeof(GUID)) == 0 && std::memcmp(&interfaceId, &IID_IVdjPluginOnlineSource, sizeof(GUID)) == 0) {
        *object = new VdjKaraoke();
        return NO_ERROR;
    }
    return CLASS_E_CLASSNOTAVAILABLE;
}
