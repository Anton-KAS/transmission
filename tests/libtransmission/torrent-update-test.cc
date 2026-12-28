// SPDX-License-Identifier: GPL-2.0-only OR GPL-3.0-only OR LicenseRef-Transmission
#include <algorithm>
#include <atomic>
#include <cstring>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include <libtransmission/crypto-utils.h>
#include <libtransmission/rpcimpl.h>
#include <libtransmission/session.h>
#include <libtransmission/topic-discovery.h>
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

TEST(TorrentUpdate, rejectsOverflowingBlockCount)
{
    // 64 TiB at 16 KiB per block would require 2^32 blocks.
    auto const data =
        "d4:infod5:filesld6:lengthi1e4:pathl1:aeed6:lengthi70368744177663e4:pathl1:beee"
        "4:name4:show12:piece lengthi1073741824e6:pieces1310720:"s +
        std::string(65536 * 20, 'x') + "ee";
    auto candidate = tr_torrent_metainfo{};
    ASSERT_TRUE(candidate.parse_update_layout(data));
    EXPECT_EQ(Status::Incompatible, compare_torrents(parse({ { "a", "1" } }), candidate).status);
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
    EXPECT_EQ(2, result->value_if<int64_t>(TR_KEY_estimated_download_bytes));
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

class NativeUpdateTest : public SessionTest
{
protected:
    void SetUp() override
    {
        settings()->get_if<tr_variant::Map>()->try_emplace(TR_KEY_torrent_added_verify_mode, "full"sv);
        SessionTest::SetUp();
    }
};

TEST_F(NativeUpdateTest, previewAgreesWithNativeRecheck)
{
    auto const old = Files{ { "first", std::string(36500, 'a') }, { "second", std::string(36500, 'b') } };
    auto const next = Files{ old[1], { "empty", "" }, old[0], { "third", std::string(25304, 'c') } };
    auto const plan = compare_torrents(parse(old), parse(next));
    ASSERT_EQ(Status::AdditionalFiles, plan.status);
    EXPECT_EQ(25304U, plan.added_bytes);
    EXPECT_EQ(32768U, plan.estimated_download_bytes);
    auto const dir = tr_pathbuf{ sandboxDir(), "/stage" };
    for (auto const& [name, bytes] : old)
    {
        createFileWithContents(tr_pathbuf{ dir, "/show/", name }, std::string_view{ bytes });
    }
    auto ctor = tr_ctor{ session_ };
    ASSERT_TRUE(ctor.set_metainfo(bencode(next)));
    ctor.set_download_dir(TR_FORCE, dir.sv());
    ctor.set_paused(TR_FORCE, true);
    auto* const tor = createTorrentAndWaitForVerifyDone(&ctor);
    ASSERT_NE(nullptr, tor);
    EXPECT_EQ(plan.estimated_download_bytes, tor->left_until_done());
    EXPECT_TRUE(tor->has_piece(3));
    EXPECT_FALSE(tor->has_piece(4));

    createFileWithContents(tr_pathbuf{ dir, "/show/third" }, std::string_view{ next.back().second });
    blockingTorrentVerify(tor);
    EXPECT_EQ(0U, tor->left_until_done());
    EXPECT_FALSE(tor->is_running());
}

TEST_F(NativeUpdateTest, missingAndShortFilesDoNotHideLaterPieces)
{
    auto const next = Files{ { "missing", "x" },
                             { "empty", "" },
                             { "partial", std::string(32767, 'b') },
                             { "last", std::string(16385, 'c') } };
    auto const dir = tr_pathbuf{ sandboxDir(), "/stage" };
    createFileWithContents(tr_pathbuf{ dir, "/show/partial" }, std::string_view{ next[2].second }.substr(0, 17000));
    createFileWithContents(tr_pathbuf{ dir, "/show/last" }, std::string_view{ next[3].second });
    auto ctor = tr_ctor{ session_ };
    ASSERT_TRUE(ctor.set_metainfo(bencode(next)));
    ctor.set_download_dir(TR_FORCE, dir.sv());
    ctor.set_paused(TR_FORCE, true);
    auto* const tor = createTorrentAndWaitForVerifyDone(&ctor);
    ASSERT_NE(nullptr, tor);
    EXPECT_FALSE(tor->has_piece(0));
    EXPECT_FALSE(tor->has_piece(1));
    EXPECT_TRUE(tor->has_piece(2));
    EXPECT_TRUE(tor->has_piece(3));
    EXPECT_EQ(32768U, tor->left_until_done());
}

TEST(TorrentUpdate, estimateCountsSharedPiecesOnce)
{
    auto const old = Files{ { "one", "a" }, { "two", "b" }, { "three", std::string(32768, 'c') } };
    auto const next = Files{ { "a", "x" }, old[0], { "b", "y" }, old[1], old[2], { "c", "z" }, { "empty", "" } };
    auto const plan = compare_torrents(parse(old), parse(next));
    ASSERT_EQ(Status::AdditionalFiles, plan.status);
    EXPECT_EQ((std::vector<tr_piece_index_t>{ 0, 2 }), plan.mixed_pieces);
    EXPECT_EQ(3U, plan.added_bytes);
    EXPECT_EQ(16384U + 5U, plan.estimated_download_bytes);
    EXPECT_EQ(Result::Verified, verify_update(parse(old), parse(next), reader(old), reader(next)));
}

TEST(TorrentUpdate, cancellationDuringStagedRead)
{
    auto const old = Files{ { "one", std::string(16384, 'a') } };
    auto const next = Files{ old.front(), { "two", "new" } };
    auto cancelled = std::atomic<bool>{ false };
    auto const cancel = [&](auto, auto, auto, auto)
    {
        cancelled = true;
        return size_t{};
    };
    EXPECT_EQ(Result::Cancelled, verify_update(parse(old), parse(next), reader(old), cancel, cancelled));
    EXPECT_EQ(Result::ReadError, verify_update(parse(old), parse(next), reader(old), {}));
}

TEST(TorrentUpdate, strictVerificationStopsOnReadFailure)
{
    auto const old = Files{ { "one", std::string(300000, 'a') } };
    auto const next = Files{ old.front(), { "two", "new" } };
    auto candidate = tr_torrent_metainfo{};
    ASSERT_TRUE(candidate.parse_update_layout(bencode(next, 524288)));
    auto calls = size_t{};
    auto const fail = [&](auto, auto, auto, auto)
    {
        ++calls;
        return size_t{};
    };
    EXPECT_EQ(Result::ReadError, verify_update(parse(old), candidate, fail, fail));
    EXPECT_EQ(1U, calls);
    EXPECT_EQ(Result::Verified, verify_update(parse(old), candidate, reader(old), reader(next)));
}

using TopicDiscovery = SandboxedTest;

namespace
{
constexpr auto Rules = R"({"version":1,"providers":[
    {"provider_id":"alpha","topic_prefix":"https://forum.example/topics?id="},
    {"provider_id":"beta","topic_prefix":"https://other.example/thread?t="}
]})"sv;
} // namespace

TEST_F(TopicDiscovery, strictMatching)
{
    EXPECT_EQ("disabled"sv, TopicRules::load(sandboxDir()).match({}).status);
    createFileWithContents(tr_pathbuf{ sandboxDir(), "/topic-providers.json" }, Rules);
    auto const rules = TopicRules::load(sandboxDir());
    ASSERT_TRUE(rules.enabled());
    auto const url = "https://forum.example/topics?id=42"s;
    auto const match = rules.match({ url, url });
    EXPECT_EQ("matched"sv, match.status);
    EXPECT_EQ("alpha", match.provider);
    EXPECT_EQ("42", match.topic);
    EXPECT_EQ("ambiguous"sv, rules.match({ url, url + "1" }).status);
    EXPECT_EQ("ambiguous"sv, rules.match({ url, "https://other.example/thread?t=42" }).status);
    EXPECT_EQ("invalid_topic"sv, rules.match({ url, url + "1", url + "#" }).status);
    EXPECT_EQ("invalid_topic"sv, rules.match({ url + "#", url + "1", url }).status);
    for (auto const* other : { "http://forum.example/topics?id=42",
                               "https://forum.example@evil.example/topics?id=42",
                               "https://forum.example.evil.example/topics?id=42",
                               "https://forum.example/other?id=42",
                               "https://forum.example:8443/topics?id=42",
                               "https://forum.example/topics?other=42" })
    {
        EXPECT_EQ("unrecognized"sv, rules.match({ other }).status);
    }
    for (auto const* suffix : { "", "-1", "0", "01", "2&id=3", "2#x", "%31", "9223372036854775808" })
    {
        EXPECT_EQ("invalid_topic"sv, rules.match({ "https://forum.example/topics?id="s + suffix }).status);
    }
}

TEST_F(TopicDiscovery, invalidConfiguration)
{
    auto const path = tr_pathbuf{ sandboxDir(), "/topic-providers.json" };
    createFileWithContents(path, R"({"version":1,"providers":[]})"sv);
    EXPECT_EQ("disabled"sv, TopicRules::load(sandboxDir()).match({}).status);
    createFileWithContents(path, std::string(65536U, ' ') + std::string{ Rules });
    EXPECT_EQ("invalid_config"sv, TopicRules::load(sandboxDir()).match({}).status);
    for (auto const* bad : { "{}",
                             R"({"version":true,"providers":[]})",
                             R"({"version":2,"providers":[]})",
                             R"({"version":1,"providers":[{}]})",
                             R"({"version":1,"providers":[{"provider_id":"x","topic_prefix":"http://a.example/t?id="}]})",
                             R"({"version":1,"providers":[{"provider_id":"x","topic_prefix":"https://u@a.example/t?id="}]})" })
    {
        createFileWithContents(path, bad);
        EXPECT_EQ("invalid_config"sv, TopicRules::load(sandboxDir()).match({}).status);
    }
    for (auto const& [from, to] : Files{ { "beta", "alpha" }, { "other.example/thread?t", "forum.example/topics?id" } })
    {
        auto dup = std::string{ Rules };
        dup.replace(dup.find(from), from.size(), to);
        createFileWithContents(path, dup);
        EXPECT_EQ("invalid_config"sv, TopicRules::load(sandboxDir()).match({}).status);
    }
}

TEST_F(TorrentUpdateRpc, topicPreview)
{
    auto const request = [&](std::string const& args)
    {
        auto response = tr_variant{};
        auto const json = R"({"jsonrpc":"2.0","id":1,"method":"torrent_topic_preview","params":)"s + args + "}";
        tr_rpc_request_exec(session_, json, [&response](tr_session*, tr_variant&& value) { response = std::move(value); });
        auto const* map = response.get_if<tr_variant::Map>();
        auto const* result = map != nullptr ? map->find_if<tr_variant::Map>(TR_KEY_result) : nullptr;
        if (result == nullptr)
        {
            EXPECT_TRUE(map != nullptr && map->contains(TR_KEY_error));
            return "error"s;
        }
        auto const status = result->value_if<std::string_view>(TR_KEY_status).value_or(""sv);
        if (status == "matched"sv)
        {
            EXPECT_EQ("alpha"sv, result->value_if<std::string_view>(TR_KEY_provider_id));
            EXPECT_EQ("42"sv, result->value_if<std::string_view>(TR_KEY_topic_id));
        }
        else
        {
            EXPECT_EQ(1U, result->size());
        }
        return std::string{ status };
    };
    auto const url = "https://forum.example/topics?id=42"s;
    auto const args = R"({"topic_url":")"s + url + R"("})";
    EXPECT_EQ("disabled", request(args));
    EXPECT_EQ("disabled", request(R"({"metainfo":"YmFk"})"));
    closeSession();
    createFileWithContents(tr_pathbuf{ sandboxDir(), "/topic-providers.json" }, Rules);
    session_ = tr_sessionInit(sandboxDir(), true, quietSettings());
    EXPECT_EQ("matched", request(args));
    EXPECT_EQ("error", request(R"({"topic_url":"x","metainfo":"x"})"));
    EXPECT_EQ("error", request(R"({"metainfo":"YmFk"})"));
    auto const valid = bencode({ { "a", "1" } });
    for (auto const& bad : { "i1e"s, "le"s, "de"s, valid + "junk" })
    {
        EXPECT_EQ("error", request(R"({"metainfo":")"s + tr_base64_encode(bad) + R"("})"));
    }
    EXPECT_EQ("error", request(R"({"metainfo":"!)"s + tr_base64_encode(valid) + R"("})"));
    auto const field = [](std::string_view key, std::string const& value)
    {
        return std::to_string(key.size()) + ":" + std::string{ key } + std::to_string(value.size()) + ":" + value;
    };
    auto const from_file = [&](std::string const& outside, std::string const& inside)
    {
        auto data = bencode({ { "a", "1" } });
        data.insert(data.size() - 2, inside);
        data.insert(1, outside);
        return request(R"({"metainfo":")"s + tr_base64_encode(data) + R"("})");
    };
    EXPECT_EQ("unrecognized", from_file({}, {}));
    for (auto key : { "comment", "comment.utf-8", "publisher-url", "publisher-url.utf-8" })
    {
        EXPECT_EQ("matched", from_file(field(key, url), {}));
    }
    for (auto key : { "publisher-url", "publisher-url.utf-8" })
    {
        EXPECT_EQ("matched", from_file({}, field(key, url)));
        EXPECT_EQ("ambiguous", from_file(field("comment", url), field(key, url + "1")));
    }
    EXPECT_EQ("ambiguous", from_file(field("comment", url) + field("comment.utf-8", url + "1"), {}));
    auto const long_comment = field("comment", std::string(4097, 'a'));
    EXPECT_EQ("unrecognized", from_file(long_comment, {}));
    EXPECT_EQ("matched", from_file(long_comment, field("publisher-url", url)));
    EXPECT_TRUE(session_->torrents().empty());
}
} // namespace libtransmission::test
