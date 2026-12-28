// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#include "libtransmission/torrent-update.h"

#include <algorithm>
#include <limits>
#include <map>
#include <optional>
#include <string>
#include <string_view>

#include "libtransmission/file-piece-map.h"
#include "libtransmission/torrent-metainfo.h"
#include "libtransmission/verify.h"

namespace libtransmission
{
namespace
{
using FileMap = std::map<std::string_view, tr_file_index_t>;

bool index_files(tr_torrent_metainfo const& info, FileMap& files)
{
    auto total = uint64_t{};
    for (tr_file_index_t i = 0; i < info.file_count(); ++i)
    {
        auto const path = std::string_view{ info.file_subpath(i) };
        if (path.empty() || path.front() == '/' || path.back() == '/' || path.find("//") != path.npos ||
            !files.emplace(path, i).second || info.file_size(i) > std::numeric_limits<uint64_t>::max() - total)
        {
            return false;
        }
        total += info.file_size(i);
    }

    // Reject a file that would also have to be a directory.
    auto prefix = std::string{};
    for (auto const& file : files)
    {
        prefix.assign(file.first);
        prefix.push_back('/');
        auto const child = files.lower_bound(prefix);
        if (child != files.end() && child->first.substr(0, prefix.size()) == prefix)
        {
            return false;
        }
    }
    return total != 0 && total == info.total_size() && info.piece_size() != 0 &&
        (total - 1) / tr_block_info::BlockSize < std::numeric_limits<tr_block_index_t>::max() &&
        (total - 1) / info.piece_size() + 1 == info.piece_count();
}
} // namespace

TorrentUpdate compare_torrents(tr_torrent_metainfo const& installed, tr_torrent_metainfo const& candidate)
{
    using Status = TorrentUpdate::Status;
    if (!installed.has_v1_metadata() || !candidate.has_v1_metadata() || installed.has_v2_metadata() ||
        candidate.has_v2_metadata())
    {
        return {};
    }
    if (installed.info_hash() == candidate.info_hash())
    {
        return { Status::Unchanged, 0, {}, {} };
    }

    auto old_files = FileMap{};
    auto new_files = FileMap{};
    auto const incompatible = TorrentUpdate{ Status::Incompatible, 0, {}, {} };
    if (installed.name() != candidate.name() || installed.is_private() != candidate.is_private() ||
        installed.file_count() >= candidate.file_count() || installed.total_size() >= candidate.total_size() ||
        !index_files(installed, old_files) || !index_files(candidate, new_files))
    {
        return incompatible;
    }

    auto result = TorrentUpdate{};
    result.original.resize(candidate.file_count());
    for (auto const& [path, index] : old_files)
    {
        auto const iter = new_files.find(path);
        if (iter == new_files.end() || installed.file_size(index) != candidate.file_size(iter->second))
        {
            return incompatible;
        }
        result.original[iter->second] = index;
    }

    // File spans are in torrent order. Count each touched piece once even
    // when several additions and retained files share the same piece.
    auto const map = tr_file_piece_map{ candidate };
    auto previous = std::optional<bool>{};
    auto previous_end = tr_piece_index_t{};
    auto counted_end = tr_piece_index_t{};
    for (tr_file_index_t i = 0; i < candidate.file_count(); ++i)
    {
        if (candidate.file_size(i) == 0)
        {
            continue;
        }
        auto const span = map.piece_span_for_file(i);
        auto const retained = result.original[i].has_value();
        if (previous && *previous != retained && span.begin < previous_end &&
            (result.mixed_pieces.empty() || result.mixed_pieces.back() != span.begin))
        {
            result.mixed_pieces.push_back(span.begin);
        }
        if (!retained)
        {
            auto const first = std::max(span.begin, counted_end);
            if (first < span.end)
            {
                result.estimated_download_bytes += candidate.block_info().byte_span_for_piece(span.end - 1).end -
                    candidate.piece_loc(first).byte;
            }
            counted_end = span.end;
        }
        previous = retained;
        previous_end = span.end;
    }
    result.status = Status::AdditionalFiles;
    result.added_bytes = candidate.total_size() - installed.total_size();
    return result;
}

UpdateVerification verify_update(
    tr_torrent_metainfo const& installed,
    tr_torrent_metainfo const& candidate,
    UpdateReader const& retained,
    UpdateReader const& staged,
    std::atomic<bool> const& abort_flag)
{
    auto const plan = compare_torrents(installed, candidate);
    if (plan.status != TorrentUpdate::Status::AdditionalFiles)
    {
        return UpdateVerification::Incompatible;
    }

    auto const read = [&](tr_file_index_t file, uint64_t offset, std::byte* buf, size_t size)
    {
        auto const old = plan.original[file];
        auto const& source = old ? retained : staged;
        return source ? source(old.value_or(file), offset, buf, size) : size_t{};
    };
    switch (tr_verify_worker::verify_all(candidate, read, abort_flag))
    {
    case tr_verify_worker::Result::Cancelled:
        return UpdateVerification::Cancelled;
    case tr_verify_worker::Result::Verified:
        return UpdateVerification::Verified;
    case tr_verify_worker::Result::Mismatch:
        return UpdateVerification::Mismatch;
    case tr_verify_worker::Result::ReadError:
        return UpdateVerification::ReadError;
    }
    return UpdateVerification::ReadError;
}
} // namespace libtransmission
