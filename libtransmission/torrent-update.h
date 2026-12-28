// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <optional>
#include <vector>

#include "libtransmission/transmission.h"

struct tr_torrent_metainfo;

namespace libtransmission
{
// A metadata comparison is not permission to replace a torrent. The caller must
// also check the source, filesystem, session state and policy at commit time.
struct TorrentUpdate
{
    enum class Status
    {
        Unsupported,
        Unchanged,
        Incompatible,
        AdditionalFiles
    };

    Status status = Status::Unsupported;
    uint64_t added_bytes = 0;
    // Indexed by candidate file, nullopt for a new file.
    std::vector<std::optional<tr_file_index_t>> original;
    std::vector<tr_piece_index_t> mixed_pieces;
    // Whole candidate pieces touching additions, assuming all retained pieces verify.
    uint64_t estimated_download_bytes = 0;
};

[[nodiscard]] TorrentUpdate compare_torrents(tr_torrent_metainfo const& installed, tr_torrent_metainfo const& candidate);

enum class UpdateVerification
{
    Incompatible,
    Cancelled,
    ReadError,
    Mismatch,
    Verified
};

// Return the number of bytes read. Zero indicates a read error.
// File indices are local to the supplied source. The verifier never opens paths.
using UpdateReader = std::function<size_t(tr_file_index_t, uint64_t, std::byte*, size_t)>;

// Verify the complete candidate using retained bytes from the installed files
// and only the additions from independent staging. No live torrent is needed.
[[nodiscard]] UpdateVerification verify_update(
    tr_torrent_metainfo const& installed,
    tr_torrent_metainfo const& candidate,
    UpdateReader const& retained,
    UpdateReader const& staged,
    std::atomic<bool> const& abort_flag = { false });
} // namespace libtransmission
