// This file Copyright © Mnemosyne LLC.
// It may be used under GPLv2 (SPDX: GPL-2.0-only), GPLv3 (SPDX: GPL-3.0-only),
// or any future license endorsed by Mnemosyne LLC.
// License text can be found in the licenses/ folder.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstddef> // std::byte
#include <cstdint> // uint64_t, uint32_t
#include <memory>
#include <mutex>
#include <optional>
#include <thread>
#include <utility> // for std::move()
#include <vector>

#include "libtransmission/transmission.h"

#include "libtransmission/crypto-utils.h"
#include "libtransmission/file.h"
#include "libtransmission/tr-macros.h"
#include "libtransmission/verify.h"

using namespace std::chrono_literals;

namespace
{
[[nodiscard]] auto current_time_secs()
{
    return std::chrono::time_point_cast<std::chrono::seconds>(std::chrono::steady_clock::now());
}

// Both ordinary rechecks and isolated verification use the same piece walk.
// A normal recheck needs every outcome, even after a missing file. A strict
// check stops on the first failure without updating a live torrent.
enum class VerifyMode
{
    Recheck,
    Strict
};

template<VerifyMode Mode, typename Read, typename Checked>
std::optional<tr_verify_worker::Result> verify_pieces(
    tr_torrent_metainfo const& metainfo,
    Read const& read,
    Checked const& checked,
    std::atomic<bool> const& abort_flag)
{
    using Result = tr_verify_worker::Result;

    auto buffer = std::vector<std::byte>(1024U * 256U);
    auto sha = tr_sha1{};
    auto piece = tr_piece_index_t{};
    auto piece_pos = uint32_t{};
    auto outcome = Result::Verified;
    bool readable = true;

    for (tr_file_index_t file = 0; file < metainfo.file_count(); ++file)
    {
        auto const length = metainfo.file_size(file);
        for (uint64_t offset = 0; offset < length;)
        {
            if (abort_flag)
            {
                return Result::Cancelled;
            }
            if (piece >= metainfo.piece_count())
            {
                return std::nullopt;
            }

            auto const left = metainfo.piece_size(piece) - piece_pos;
            auto const size = static_cast<size_t>(std::min<uint64_t>({ length - offset, left, buffer.size() }));
            auto n = read(file, offset, buffer.data(), size);
            if (abort_flag)
            {
                return Result::Cancelled;
            }
            if (n == 0 || n > size)
            {
                if constexpr (Mode == VerifyMode::Strict)
                {
                    return Result::ReadError;
                }
                readable = false;
                n = size;
            }
            else if (readable)
            {
                sha.add(buffer.data(), n);
            }
            offset += n;
            piece_pos += static_cast<uint32_t>(n);
            if (n == left)
            {
                auto const valid = readable && sha.finish() == metainfo.piece_hash(piece);
                if (!valid)
                {
                    outcome = readable ? Result::Mismatch : Result::ReadError;
                    if constexpr (Mode == VerifyMode::Strict)
                    {
                        return outcome;
                    }
                }
                checked(piece, valid);
                sha.clear();
                readable = true;
                ++piece;
                piece_pos = 0;
            }
        }
    }

    if (piece != metainfo.piece_count() || piece_pos != 0)
    {
        return std::nullopt;
    }
    return outcome;
}
} // namespace

tr_verify_worker::Result tr_verify_worker::verify_all(
    tr_torrent_metainfo const& metainfo,
    Reader const& read,
    std::atomic<bool> const& abort_flag)
{
    if (!read || metainfo.piece_count() == 0)
    {
        return Result::ReadError;
    }
    return verify_pieces<VerifyMode::Strict>(
               metainfo,
               read,
               [](tr_piece_index_t, bool) {},
               abort_flag)
        .value_or(Result::Mismatch);
}

void tr_verify_worker::verify_torrent(
    Mediator& verify_mediator,
    std::atomic<bool> const& abort_flag,
    std::chrono::milliseconds const sleep_per_seconds_during_verify)
{
    verify_mediator.on_verify_started();

    tr_sys_file_t fd = TR_BAD_SYS_FILE;
    auto const close_file = [&]()
    {
        if (fd != TR_BAD_SYS_FILE)
        {
            tr_sys_file_close(fd);
            fd = TR_BAD_SYS_FILE;
        }
    };
    auto const read = [&](tr_file_index_t file, uint64_t offset, std::byte* buf, size_t size)
    {
        if (offset == 0)
        {
            close_file();
            if (auto const found = verify_mediator.find_file(file))
            {
                fd = tr_sys_file_open(found->c_str(), TR_SYS_FILE_READ | TR_SYS_FILE_SEQUENTIAL, 0);
            }
        }
        auto n = uint64_t{};
        return fd != TR_BAD_SYS_FILE && tr_sys_file_read_at(fd, buf, size, offset, &n) ? static_cast<size_t>(n) : 0U;
    };

    auto last_slept_at = current_time_secs();
    auto const checked = [&](tr_piece_index_t piece, bool valid)
    {
        verify_mediator.on_piece_checked(piece, valid);
        if (sleep_per_seconds_during_verify > std::chrono::milliseconds::zero())
        {
            if (auto const now = current_time_secs(); last_slept_at != now)
            {
                last_slept_at = now;
                std::this_thread::sleep_for(sleep_per_seconds_during_verify);
            }
        }
    };
    auto const result = verify_pieces<VerifyMode::Recheck>(verify_mediator.metainfo(), read, checked, abort_flag);
    close_file();
    verify_mediator.on_verify_done(abort_flag || !result || result == Result::Cancelled);
}

void tr_verify_worker::verify_thread_func()
{
    for (;;)
    {
        {
            auto const lock = std::scoped_lock{ verify_mutex_ };

            if (stop_current_)
            {
                stop_current_ = false;
                stop_current_cv_.notify_one();
            }

            if (std::empty(todo_))
            {
                current_node_.reset();
                verify_thread_id_.reset();
                return;
            }

            current_node_ = std::move(todo_.extract(std::begin(todo_)).value());
        }

        verify_torrent(*current_node_->mediator_, stop_current_, sleep_per_seconds_during_verify_);
    }
}

void tr_verify_worker::add(std::unique_ptr<Mediator> mediator, tr_priority_t priority)
{
    auto const lock = std::scoped_lock{ verify_mutex_ };

    mediator->on_verify_queued();
    todo_.emplace(std::move(mediator), priority);

    if (!verify_thread_id_)
    {
        auto thread = std::thread(&tr_verify_worker::verify_thread_func, this);
        verify_thread_id_ = thread.get_id();
        thread.detach();
    }
}

void tr_verify_worker::remove(tr_sha1_digest_t const& info_hash)
{
    auto lock = std::unique_lock(verify_mutex_);

    if (current_node_ && current_node_->matches(info_hash))
    {
        stop_current_ = true;
        stop_current_cv_.wait(lock, [this]() { return !stop_current_; });
    }
    else if (auto const iter = std::find_if(
                 std::begin(todo_),
                 std::end(todo_),
                 [&info_hash](auto const& node) { return node.matches(info_hash); });
             iter != std::end(todo_))
    {
        iter->mediator_->on_verify_done(true /*aborted*/);
        todo_.erase(iter);
    }
}

tr_verify_worker::~tr_verify_worker()
{
    {
        auto const lock = std::scoped_lock{ verify_mutex_ };
        stop_current_ = true;
        todo_.clear();
    }

    while (verify_thread_id_.has_value())
    {
        std::this_thread::sleep_for(20ms);
    }
}

void tr_verify_worker::set_sleep_per_seconds_during_verify(std::chrono::milliseconds const sleep_per_seconds_during_verify)
{
    sleep_per_seconds_during_verify_ = sleep_per_seconds_during_verify;
}

int tr_verify_worker::Node::compare(Node const& that) const noexcept
{
    // prefer higher-priority torrents
    if (priority_ != that.priority_)
    {
        return priority_ > that.priority_ ? -1 : 1;
    }

    // prefer smaller torrents, since they will verify faster
    auto const& metainfo = mediator_->metainfo();
    auto const& that_metainfo = that.mediator_->metainfo();
    if (metainfo.total_size() != that_metainfo.total_size())
    {
        return metainfo.total_size() < that_metainfo.total_size() ? -1 : 1;
    }

    // uniqueness check
    auto const& this_hash = metainfo.info_hash();
    auto const& that_hash = that_metainfo.info_hash();
    if (this_hash != that_hash)
    {
        return this_hash < that_hash ? -1 : 1;
    }

    return 0;
}
