// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#pragma once

#include <string>
#include <string_view>
#include <vector>

namespace libtransmission
{
struct TopicMatch
{
    std::string_view status;
    std::string provider;
    std::string topic;
};

// Immutable per session. A match is a discovery hint, never a trusted URL or binding.
class TopicRules
{
public:
    [[nodiscard]] static TopicRules load(std::string_view config_dir);
    [[nodiscard]] TopicMatch match(std::vector<std::string> const& hints) const;
    [[nodiscard]] bool enabled() const noexcept
    {
        return !rules_.empty();
    }

private:
    struct Rule
    {
        std::string provider;
        std::string prefix;
    };
    std::vector<Rule> rules_;
    bool invalid_ = false;
};
} // namespace libtransmission
