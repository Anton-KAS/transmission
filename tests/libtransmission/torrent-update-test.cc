// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#include <algorithm>
#include <cstring>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <libtransmission/crypto-utils.h>
#include <libtransmission/rpcimpl.h>
#include <libtransmission/session.h>
#include <libtransmission/torrent-update.h>

#include "gtest/gtest.h"
#include "test-fixtures.h"

using namespace std::literals;

namespace libtransmission::test
{
namespace
{
using Files = std::vector<std::pair<std::string, std::string>>;
using Status = TorrentUpdate::Status;
using Result = UpdateVerification;

auto bencode(Files const& files, size_t piece_size = 16384)
{
    auto const string = [](std::string const& s)
    {
        return std::to_string(s.size()) + ":" + s;
    };
    auto data = std::string{};
    auto benc = "d4:infod5:filesl"s;
    for (auto const& [name, bytes] : files)
    {
        benc += "d6:lengthi" + std::to_string(bytes.size()) + "e4:pathl" + string(name) + "ee";
        data += bytes;
    }
    auto hashes = std::string{};
    for (size_t pos = 0; pos < data.size(); pos += piece_size)
    {
        auto const hash = tr_sha1::digest(std::string_view{ data }.substr(pos, piece_size));
        hashes.append(reinterpret_cast<char const*>(hash.data()), hash.size());
    }
    return benc + "e4:name4:show12:piece lengthi" + std::to_string(piece_size) + "e6:pieces" + string(hashes) + "ee";
}

auto parse(Files const& files)
{
    auto info = tr_torrent_metainfo{};
    EXPECT_TRUE(info.parse_benc(bencode(files)));
    return info;
}

UpdateReader reader(Files const& files)
{
    return [&files](tr_file_index_t i, uint64_t offset, std::byte* buf, size_t size)
    {
        auto const& bytes = files.at(i).second;
        if (offset >= bytes.size())
        {
            return size_t{};
        }
        // Exercise short reads as well as file and piece boundaries.
        auto const n = std::min<size_t>({ size, bytes.size() - offset, 719 });
        std::memcpy(buf, bytes.data() + offset, n);
        return n;
    };
}
} // namespace

TEST(TorrentUpdate, mixedPieces)
{
    auto old = Files{ { "a", std::string(16385, 'a') }, { "b", "bb" } };
    auto next = Files{ old[1], { "empty", "" }, { "c", "cc" }, old[0] };
    auto const installed = parse(old);
    auto const candidate = parse(next);
    auto const plan = compare_torrents(installed, candidate);
    ASSERT_EQ(Status::AdditionalFiles, plan.status);
    EXPECT_EQ(2U, plan.added_bytes);
    EXPECT_EQ((std::vector<std::optional<tr_file_index_t>>{ 1, {}, {}, 0 }), plan.original);
    EXPECT_EQ(std::vector<tr_piece_index_t>{ 0 }, plan.mixed_pieces);

    next[0].second.clear();
    next[3].second.clear();
    EXPECT_EQ(Result::Verified, verify_update(installed, candidate, reader(old), reader(next)));
    EXPECT_EQ(Result::ReadError, verify_update(installed, candidate, reader(old), {}));
    old[0].second.back() = 'x';
    EXPECT_EQ(Result::Mismatch, verify_update(installed, candidate, reader(old), reader(next)));
}

TEST(TorrentUpdate, appendedEpisode)
{
    for (size_t const length : { 16383U, 16384U, 16385U })
    {
        auto const old = Files{ { "one", std::string(length, '1') } };
        auto next = Files{ old.front(), { "two", std::string(16385, '2') } };
        auto const installed = parse(old);
        auto const candidate = parse(next);
        auto const plan = compare_torrents(installed, candidate);
        ASSERT_EQ(Status::AdditionalFiles, plan.status);
        EXPECT_EQ(length == 16384, plan.mixed_pieces.empty());
        EXPECT_EQ(Result::Verified, verify_update(installed, candidate, reader(old), reader(next)));
        next.back().second.front() = 'x';
        EXPECT_EQ(Result::Mismatch, verify_update(installed, candidate, reader(old), reader(next)));
        EXPECT_EQ(Result::ReadError, verify_update(installed, candidate, {}, reader(next)));
    }
}

TEST(TorrentUpdate, incompatible)
{
    auto const installed = parse({ { "a", "1" } });
    EXPECT_EQ(Status::Unchanged, compare_torrents(installed, installed).status);
    EXPECT_EQ(Status::Unsupported, compare_torrents({}, installed).status);
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, parse({ { "a", "2" } })).status);
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, parse({ { "b", "1" }, { "c", "2" } })).status);
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, parse({ { "a", "11" }, { "b", "2" } })).status);
    auto collision = parse({ { "a", "1" }, { "b", "2" } });
    collision.set_file_subpath(1, collision.file_subpath(0));
    EXPECT_EQ(Result::Incompatible, verify_update(installed, collision, {}, {}));
    collision.set_file_subpath(1, collision.file_subpath(0) + "/child");
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, collision).status);
}

TEST(TorrentUpdate, changedPieceSize)
{
    auto const old = Files{ { "a", std::string(16384, 'a') } };
    auto const next = Files{ old.front(), { "b", std::string(16384, 'b') } };
    auto const installed = parse(old);
    auto candidate = tr_torrent_metainfo{};
    ASSERT_TRUE(candidate.parse_update_layout(bencode(next, 32768)));
    EXPECT_EQ(std::vector<tr_piece_index_t>{ 0 }, compare_torrents(installed, candidate).mixed_pieces);
    EXPECT_EQ(Result::Verified, verify_update(installed, candidate, reader(old), reader(next)));
    auto const oversized = [](auto, auto, auto, size_t size)
    {
        return size + 1;
    };
    EXPECT_EQ(Result::ReadError, verify_update(installed, candidate, oversized, reader(next)));
}

TEST(TorrentUpdate, rejectsAmbiguousLayouts)
{
    auto const installed = parse({ { "a", "1" } });
    auto const data = bencode({ { "a", "1" }, { "b", "2" } });
    auto candidate = tr_torrent_metainfo{};
    auto load = [&](std::string const& extra)
    {
        auto copy = data;
        copy.insert(copy.size() - 2, extra);
        ASSERT_TRUE(candidate.parse_update_layout(copy));
    };
    load("7:privatei1e");
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, candidate).status);
    load("12:meta versioni2e");
    EXPECT_EQ(Status::Unsupported, compare_torrents(installed, candidate).status);

    auto renamed = data;
    renamed.replace(renamed.find("show"), 4, "test");
    ASSERT_TRUE(candidate.parse_update_layout(renamed));
    EXPECT_EQ(Status::Incompatible, compare_torrents(installed, candidate).status);
    ASSERT_TRUE(candidate.parse_update_layout(data));
    for (auto path : { "show//b", "show/b/", "/show/b" })
    {
        candidate.set_file_subpath(1, path);
        EXPECT_EQ(Status::Incompatible, compare_torrents(installed, candidate).status);
    }
}

TEST(TorrentUpdate, boundedLayout)
{
    auto files = Files{};
    for (int i = 0; i < 1024; ++i)
    {
        files.emplace_back(std::to_string(i), "x");
    }
    auto data = bencode(files);
    auto candidate = tr_torrent_metainfo{};
    EXPECT_FALSE(
        candidate.parse_update_layout("d4:infod6:lengthi-1e4:name1:a12:piece lengthi16384e6:pieces20:aaaaaaaaaaaaaaaaaaaaee"));
    EXPECT_FALSE(candidate.parse_update_layout(bencode({ { "a", "1" } }, 8192)));
    EXPECT_TRUE(candidate.parse_update_layout(data));
    data.replace(data.find("4:show"), 6, "4096:" + std::string(4096, 'a'));
    EXPECT_FALSE(candidate.parse_update_layout(data));
}

using TorrentUpdateRpc = SessionTest;

TEST_F(TorrentUpdateRpc, preview)
{
    auto ctor = tr_ctor{ session_ };
    ASSERT_TRUE(ctor.set_metainfo(bencode({ { "a", "1" } })));
    ctor.set_paused(TR_FORCE, true);
    auto const* tor = createTorrentAndWaitForVerifyDone(&ctor);
    ASSERT_NE(nullptr, tor);
    auto const candidate = bencode({ { "a", "1" }, { "b", "2" } });
    auto const request = [&](std::string const& encoded, std::string_view hash)
    {
        auto response = tr_variant{};
        auto const json = R"({"jsonrpc":"2.0","id":1,"method":"torrent_update_preview","params":{"hash_string":")"s +
            std::string{ hash } + R"(","metainfo":")" + encoded + R"("}})";
        tr_rpc_request_exec(session_, json, [&response](tr_session*, tr_variant&& value) { response = std::move(value); });
        return response;
    };
    auto const hash = tor->metainfo().info_hash_string().sv();
    auto const response = request(tr_base64_encode(candidate), hash);
    auto const* map = response.get_if<tr_variant::Map>();
    ASSERT_NE(nullptr, map);
    auto const* result = map->find_if<tr_variant::Map>(TR_KEY_result);
    ASSERT_NE(nullptr, result);
    EXPECT_EQ("additional_files"sv, result->value_if<std::string_view>(TR_KEY_status));
    EXPECT_EQ(1, result->value_if<int64_t>(TR_KEY_size_bytes));
    auto const* added = result->find_if<tr_variant::Vector>(TR_KEY_files_added);
    ASSERT_NE(nullptr, added);
    ASSERT_EQ(1U, added->size());
    EXPECT_EQ("show/b"sv, added->front().value_if<std::string_view>());
    EXPECT_EQ(1, result->value_if<int64_t>(TR_KEY_mixed_piece_count));
    auto const check_error = [](tr_variant const& bad)
    {
        ASSERT_NE(nullptr, bad.get_if<tr_variant::Map>());
        EXPECT_NE(nullptr, bad.get_if<tr_variant::Map>()->find_if<tr_variant::Map>(TR_KEY_error));
    };
    check_error(request("YmFk", hash));
    check_error(request("", hash));
    check_error(request(std::string(8U * 1024U * 1024U + 1U, 'A'), hash));
    check_error(request(tr_base64_encode(candidate), std::string(40, '0')));
    EXPECT_EQ(1U, session_->torrents().size());
}
} // namespace libtransmission::test
