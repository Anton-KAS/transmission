// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#include "libtransmission/torrent-update.h"

#include <algorithm>
#include <limits>
#include <map>
#include <string>
#include <string_view>

#include "libtransmission/crypto-utils.h"
#include "libtransmission/torrent-metainfo.h"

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

    // A piece needs both sources iff a change of source falls inside it.
    auto offset = uint64_t{};
    auto previous = std::optional<bool>{};
    for (tr_file_index_t i = 0; i < candidate.file_count(); ++i)
    {
        if (candidate.file_size(i) == 0)
        {
            continue;
        }
        auto const retained = result.original[i].has_value();
        if (previous && *previous != retained && offset % candidate.piece_size() != 0)
        {
            auto const piece = candidate.byte_loc(offset).piece;
            if (result.mixed_pieces.empty() || result.mixed_pieces.back() != piece)
            {
                result.mixed_pieces.push_back(piece);
            }
        }
        previous = retained;
        offset += candidate.file_size(i);
    }
    result.status = Status::AdditionalFiles;
    result.added_bytes = candidate.total_size() - installed.total_size();
    return result;
}

UpdateVerification verify_update(
    tr_torrent_metainfo const& installed,
    tr_torrent_metainfo const& candidate,
    UpdateReader const& retained,
    UpdateReader const& staged)
{
    auto const plan = compare_torrents(installed, candidate);
    if (plan.status != TorrentUpdate::Status::AdditionalFiles)
    {
        return UpdateVerification::Incompatible;
    }

    auto buffer = std::vector<std::byte>(256U * 1024U);
    auto hash = tr_sha1{};
    auto piece = tr_piece_index_t{};
    auto used = uint32_t{};
    for (tr_file_index_t i = 0; i < candidate.file_count(); ++i)
    {
        auto const old = plan.original[i];
        auto const& read = old ? retained : staged;
        auto const length = candidate.file_size(i);
        for (auto offset = uint64_t{}; offset < length;)
        {
            auto const left = candidate.piece_size(piece) - used;
            auto const size = std::min<uint64_t>({ length - offset, left, buffer.size() });
            auto const n = read ? read(old.value_or(i), offset, buffer.data(), static_cast<size_t>(size)) : 0U;
            if (n == 0 || n > size)
            {
                return UpdateVerification::ReadError;
            }
            hash.add(buffer.data(), n);
            offset += n;
            used += static_cast<uint32_t>(n);
            if (n == left)
            {
                if (hash.finish() != candidate.piece_hash(piece))
                {
                    return UpdateVerification::Mismatch;
                }
                hash.clear();
                used = 0;
                ++piece;
            }
        }
    }
    return piece == candidate.piece_count() && used == 0 ? UpdateVerification::Verified : UpdateVerification::Mismatch;
}
} // namespace libtransmission
