// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#include "libtransmission/topic-discovery.h"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <system_error>

#include "libtransmission/error.h"
#include "libtransmission/file.h"
#include "libtransmission/quark.h"
#include "libtransmission/tr-strbuf.h"
#include "libtransmission/utils.h"
#include "libtransmission/variant.h"

using namespace std::literals;

namespace libtransmission
{
namespace
{
constexpr auto TokenChars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"sv;

bool token(std::string_view s)
{
    return !s.empty() && s.size() <= 64 && s.find_first_not_of(TokenChars) == s.npos;
}

// Only canonical ASCII HTTPS prefixes with one literal query key are supported.
// Do not decode, resolve, normalize or pass any part of a supplied URL to a network client.
bool valid_prefix(std::string_view s)
{
    constexpr auto Scheme = "https://"sv;
    if (s.size() > 2048 || s.substr(0, Scheme.size()) != Scheme || s.back() != '=')
    {
        return false;
    }
    s.remove_prefix(Scheme.size());
    s.remove_suffix(1);
    auto const slash = s.find('/');
    auto const query = s.find('?');
    if (slash == 0 || slash > 253 || query == s.npos || query <= slash || !token(s.substr(query + 1)))
    {
        return false;
    }
    auto host = s.substr(0, slash);
    for (;;)
    {
        auto const dot = host.find('.');
        auto const label = host.substr(0, dot);
        if (label.empty() || label.size() > 63 || label.front() == '-' || label.back() == '-' ||
            label.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789-") != label.npos)
        {
            return false;
        }
        if (dot == host.npos)
        {
            break;
        }
        host.remove_prefix(dot + 1);
    }
    auto const path = s.substr(slash, query - slash);
    return path.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-./~") == path.npos &&
        path.find("//") == path.npos && path.find("/.") == path.npos;
}
} // namespace

// Keep this grammar in sync with the worker. User labels can share the prefix.
bool is_topic_label(std::string_view label)
{
    if (tr_strv_sep(&label, "/"sv) != "topic"sv || !token(tr_strv_sep(&label, "/"sv)))
    {
        return false;
    }
    auto const id = tr_strv_sep(&label, "/"sv);
    return !id.empty() && id.size() <= 19 && id.front() != '0' && id.find_first_not_of("0123456789"sv) == id.npos &&
        (label == "pending"sv || (label.size() == 40 && label.find_first_not_of("0123456789abcdef"sv) == label.npos));
}

std::string read_topic_file(std::string_view path, size_t limit)
{
    auto const info = tr_sys_path_get_info(tr_pathbuf{ path });
    if (!info || !info->isFile() || info->size == 0 || info->size > limit)
    {
        return {};
    }
    auto const fd = tr_sys_file_open(tr_pathbuf{ path }, TR_SYS_FILE_READ, 0);
    if (fd == TR_BAD_SYS_FILE)
    {
        return {};
    }
    auto bytes = std::string(static_cast<size_t>(info->size) + 1U, '\0');
    auto count = uint64_t{};
    auto const ok = tr_sys_file_read(fd, bytes.data(), bytes.size(), &count);
    tr_sys_file_close(fd);
    if (!ok || count != info->size)
    {
        return {};
    }
    bytes.pop_back();
    return bytes;
}

std::optional<std::string> topic_fence(std::string_view config_dir)
{
    auto const path = tr_pathbuf{ config_dir, "/topic-commit.lock"sv };
    auto error = tr_error{};
    if (!tr_sys_path_exists(path, &error) && !error)
    {
        return std::nullopt;
    }
    // A malformed or unreadable fence must still block writes.
    return read_topic_file(path.sv(), 144);
}

TopicRules TopicRules::load(std::string_view config_dir)
{
    auto const path = tr_pathbuf{ config_dir, "/topic-providers.json"sv };
    auto invalid = TopicRules{};
    invalid.invalid_ = true;
    auto error = tr_error{};
    if (!tr_sys_path_exists(path, &error))
    {
        return error ? invalid : TopicRules{};
    }
    auto const info = tr_sys_path_get_info(path);
    if (!info || !info->isFile() || info->size > 64U * 1024U)
    {
        return invalid;
    }
    // Bound the read itself even if the file changed between stat and open.
    auto buffer = std::vector<char>(static_cast<size_t>(info->size) + 1U);
    auto const fd = tr_sys_file_open(path, TR_SYS_FILE_READ, 0);
    if (fd == TR_BAD_SYS_FILE)
    {
        return invalid;
    }
    auto count = uint64_t{};
    auto const ok = tr_sys_file_read(fd, buffer.data(), buffer.size(), &count);
    tr_sys_file_close(fd);
    if (!ok || count != info->size)
    {
        return invalid;
    }
    buffer.pop_back();
    auto const data = tr_variant_serde::json().parse(buffer);
    auto const* root = data ? data->get_if<tr_variant::Map>() : nullptr;
    auto const* providers = root != nullptr ? root->find_if<tr_variant::Vector>(TR_KEY_providers) : nullptr;
    auto const* version = root != nullptr ? root->find_if<int64_t>(TR_KEY_version) : nullptr;
    if (providers == nullptr || version == nullptr || *version != 1 || root->size() != 2 || providers->size() > 64)
    {
        return invalid;
    }
    auto result = TopicRules{};
    for (auto const& entry : *providers)
    {
        auto const* rule = entry.get_if<tr_variant::Map>();
        if (rule == nullptr || rule->size() != 2)
        {
            return invalid;
        }
        auto const id = rule->value_if<std::string_view>(TR_KEY_provider_id).value_or(""sv);
        auto const prefix = rule->value_if<std::string_view>(TR_KEY_topic_prefix).value_or(""sv);
        if (!token(id) || !valid_prefix(prefix) ||
            std::any_of(
                result.rules_.begin(),
                result.rules_.end(),
                [&](auto const& other) { return other.provider == id || other.prefix == prefix; }))
        {
            return invalid;
        }
        result.rules_.push_back({ std::string{ id }, std::string{ prefix } });
    }
    return result;
}

TopicMatch TopicRules::match(std::vector<std::string> const& hints) const
{
    if (!enabled())
    {
        return { invalid_ ? "invalid_config"sv : "disabled"sv, {}, {} };
    }
    auto result = TopicMatch{ "unrecognized"sv, {}, {} };
    bool ambiguous = false;
    for (std::string_view const hint : hints)
    {
        for (auto const& rule : rules_)
        {
            if (hint.substr(0, rule.prefix.size()) != rule.prefix)
            {
                continue;
            }
            auto const id = hint.substr(rule.prefix.size());
            auto number = int64_t{};
            auto const [end, error] = std::from_chars(id.data(), id.data() + id.size(), number);
            if (error != std::errc{} || end != id.data() + id.size() || number <= 0 || id.front() == '0')
            {
                return { "invalid_topic"sv, {}, {} };
            }
            if (!result.provider.empty() && (result.provider != rule.provider || result.topic != id))
            {
                ambiguous = true;
            }
            result = { "matched"sv, rule.provider, std::string{ id } };
        }
    }
    return ambiguous ? TopicMatch{ "ambiguous"sv, {}, {} } : result;
}
} // namespace libtransmission
