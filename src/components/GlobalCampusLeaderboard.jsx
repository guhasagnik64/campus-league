import React, {
  useCallback,
  useEffect,
  useMemo,
  useState,
} from "react";

import { useNavigate } from "react-router-dom";
import { io } from "socket.io-client";
import { AVAILABLE_DRILLS } from "../utils/drills";

const API_BASE_URL =
  typeof window !== "undefined" && window.location?.origin
    ? window.location.origin
    : "https://campus-league-7sfl.onrender.com";

export default function GlobalCampusLeaderboard({
  onSelectPlayer,
}) {
  const navigate = useNavigate();

  const [leaderboardFeed, setLeaderboardFeed] = useState([]);
  const [searchTerm, setSearchTerm] = useState("");
  const [loading, setLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);

  const [activeTab, setActiveTab] = useState("global");
  const [selectedGroup, setSelectedGroup] = useState("Group A");
  const [selectedDrillType, setSelectedDrillType] =
    useState("all");

  const todayDateStr = useMemo(
    () => new Date().toISOString().split("T")[0],
    []
  );

  const [availableGroups, setAvailableGroups] = useState([
    "Group A",
    "Group B",
    "Group C",
    "default_group",
  ]);

  const [availableDrills, setAvailableDrills] = useState([]);

  // ------------------------------------------------------------
  // PLAYER ROW CLICK
  // ------------------------------------------------------------

  const handlePlayerRowClick = (
    targetPlayerId,
    playerData,
    drillName
  ) => {
    const activePlayerId = localStorage.getItem("activePlayerId");

    // Parse the logged-in user object from localStorage
    let userRole = "";
    let signedInPlayerName = "Signed-in Athlete";
    try {
      const storedUser = localStorage.getItem("jsports_user");
      if (storedUser) {
        const parsedUser = JSON.parse(storedUser);
        userRole = (parsedUser.role || parsedUser.userRole || "").toLowerCase().trim();
        signedInPlayerName = parsedUser.name || parsedUser.username || "Signed-in Athlete";
      }
    } catch (e) {
      console.error("Error parsing user role:", e);
    }

    // Direct fallback checks
    if (!userRole) {
      const rawRole = localStorage.getItem("userRole") || localStorage.getItem("role") || "";
      userRole = rawRole.toLowerCase().trim();
    }

    // Check if user is admin/coach OR if current admin ID starts with 'admin_'
    const isExplicitAdmin = userRole === "admin" || userRole === "coach";
    const isAdminUser = localStorage.getItem("jsports_user")?.includes('"admin_') || false;

    const canAccess =
      isExplicitAdmin ||
      isAdminUser ||
      String(activePlayerId) === String(targetPlayerId);

    if (!canAccess) {
      alert(
        "🔒 Access Denied: This athlete's performance room is private."
      );
      return;
    }

    if (onSelectPlayer) {
      onSelectPlayer(playerData);
    }

    // Get score metrics for personalized FIFA-style card and descriptive commentary
    const pName = playerData.player_name || playerData.name || "Athlete";
    const pScore = playerData.score ?? playerData.metric ?? playerData.performance ?? playerData.highest_ovr ?? playerData.ovr_score ?? 0;

    navigate(`/portfolio/${encodeURIComponent(String(targetPlayerId || "unknown"))}`, {
      state: {
        playerData,
        signedInPlayer: signedInPlayerName,
        playDescription: `Detailed performance review for ${pName} in drill "${drillName || 'Training Session'}", achieving a score of ${pScore}. Observed and documented from the perspective of ${signedInPlayerName}.`,
      },
    });
  };

  // ------------------------------------------------------------
  // NORMALIZE LEADERBOARD PAYLOAD (Group flat players by drill)
  // ------------------------------------------------------------

  const normalizePayloadToSessions =
    useCallback(
      (rawPayload) => {
        if (!rawPayload || (Array.isArray(rawPayload) && rawPayload.length === 0)) {
          return [];
        }

        // Case 1: Already structured as sessions array
        if (Array.isArray(rawPayload) && rawPayload[0]?.players) {
          return rawPayload;
        }

        // Case 2: Object with players array
        if (typeof rawPayload === "object" && !Array.isArray(rawPayload) && rawPayload.players) {
          return [
            {
              drill_id: rawPayload.drill_id || rawPayload.drill_name || "left_foot_slalom",
              drill_name: rawPayload.drill_name || rawPayload.drill_id || "Left Foot Outside Cut Slalom",
              date: rawPayload.date || todayDateStr,
              players: rawPayload.players,
            },
          ];
        }

        // Case 3: Flat array of player records directly from /api/leaderboard or /api/v1/league/leaderboard
        if (Array.isArray(rawPayload)) {
          const sessionsMap = {};

          rawPayload.forEach((player) => {
            const rawDrill = player.drill_type || player.drillType || player.drill_id || player.drillName || "left_foot_slalom";

            if (!sessionsMap[rawDrill]) {
              sessionsMap[rawDrill] = {
                drill_id: rawDrill,
                drill_name: player.drillName || player.drill_name || rawDrill,
                date: player.date || player.created_at || player.createdAt || todayDateStr,
                players: []
              };
            }
            sessionsMap[rawDrill].players.push(player);
          });

          return Object.values(sessionsMap);
        }

        return [];
      },
      [todayDateStr]
    );

  // ------------------------------------------------------------
  // EXTRACT GROUP / DRILL FILTER OPTIONS
  // ------------------------------------------------------------

  const extractFilterOptions =
    useCallback((feed) => {
      const drillsSet = new Set();

      const groupsSet = new Set([
        "Group A",
        "Group B",
        "Group C",
        "default_group",
      ]);

      feed.forEach((session) => {
        if (
          session.drill_name ||
          session.drill_id
        ) {
          drillsSet.add(
            session.drill_name ||
              session.drill_id
          );
        }

        (
          session.players || []
        ).forEach((player) => {
          if (player.group_id) {
            groupsSet.add(
              player.group_id
            );
          }

          if (player.squad) {
            groupsSet.add(
              player.squad
            );
          }
        });
      });

      setAvailableDrills(
        Array.from(drillsSet)
      );

      setAvailableGroups(
        Array.from(groupsSet)
      );
    }, []);

  // ------------------------------------------------------------
  // FETCH LEADERBOARD
  // ------------------------------------------------------------

  const fetchLeaderboard =
    useCallback(
      async (showLoader = true) => {
        if (showLoader) {
          setLoading(true);
        }

        setIsRefreshing(true);

        try {
          const params = new URLSearchParams({ type: activeTab });
          if (activeTab === "group" && selectedGroup) {
            params.set("group_id", selectedGroup);
          }

          const endpoint = `${API_BASE_URL}/api/v1/league/leaderboard?${params.toString()}`;
          const response = await fetch(endpoint);

          if (response.ok) {
            const data = await response.json();

            const rawContent =
              data.leaderboard ||
              data.leaderboardFeed ||
              data.analytics ||
              data;

            const normalizedFeed =
              normalizePayloadToSessions(
                rawContent
              );

            if (
              normalizedFeed.length > 0
            ) {
              setLeaderboardFeed(
                normalizedFeed
              );

              extractFilterOptions(
                normalizedFeed
              );

              return;
            }
          }

          const cacheResponse =
            await fetch(
              "/coach_intel_cache.json"
            );

          if (cacheResponse.ok) {
            const cacheData =
              await cacheResponse.json();

            const fallbackFeed =
              normalizePayloadToSessions(
                cacheData.leaderboardFeed ||
                  cacheData.rankings ||
                  cacheData
              );

            setLeaderboardFeed(
              fallbackFeed
            );

            extractFilterOptions(
              fallbackFeed
            );
          } else {
            setLeaderboardFeed([]);
          }
        } catch (error) {
          console.error(
            "Error fetching leaderboard payload:",
            error
          );

          setLeaderboardFeed([]);
        } finally {
          setLoading(false);
          setIsRefreshing(false);
        }
      },
      [
        activeTab,
        selectedGroup,
        normalizePayloadToSessions,
        extractFilterOptions,
      ]
    );

  useEffect(() => {
    fetchLeaderboard(true);
  }, [fetchLeaderboard]);

  useEffect(() => {
    const socket = io(API_BASE_URL, {
      transports: ["websocket", "polling"],
    });

    const handleTelemetryUpdate = () => {
      fetchLeaderboard(false);
    };

    socket.on("ui_telemetry_broadcast", handleTelemetryUpdate);

    return () => {
      socket.off("ui_telemetry_broadcast", handleTelemetryUpdate);
      socket.disconnect();
    };
  }, [fetchLeaderboard]);

  const filteredSessions =
    useMemo(() => {
      const normalizedSearch =
        searchTerm
          .trim()
          .toLowerCase();

      return leaderboardFeed
        .map((session) => {
          const sessionDrillName =
            session.drill_name ||
            session.drill_id ||
            "Completed Drill";

          const normalizedSessionDrill = String(sessionDrillName).toLowerCase().replace(/[_-\s]/g, "");
          const normalizedSelectedDrill = String(selectedDrillType).toLowerCase().replace(/[_-\s]/g, "");

          const matchesDrillFilter =
            selectedDrillType === "all" ||
            normalizedSessionDrill === normalizedSelectedDrill ||
            normalizedSessionDrill.includes(normalizedSelectedDrill) ||
            normalizedSelectedDrill.includes(normalizedSessionDrill);

          if (!matchesDrillFilter) {
            return null;
          }

          const playersList =
            (
              session.players || []
            ).filter((player) => {
              const playerGroup =
                player.group_id ||
                player.squad ||
                "default_group";

              const normalizedPlayerGroup = String(playerGroup).toLowerCase().replace(/[_-\s]/g, "");
              const normalizedSelectedGroup = String(selectedGroup).toLowerCase().replace(/[_-\s]/g, "");

              const matchesGroup =
                activeTab === "global" ||
                normalizedPlayerGroup === normalizedSelectedGroup ||
                normalizedPlayerGroup.includes(normalizedSelectedGroup);

              const playerName =
                player.player_name ||
                player.name ||
                player.player_id ||
                player.id ||
                "";

              const matchesSearch =
                !normalizedSearch ||
                String(playerName)
                  .toLowerCase()
                  .includes(
                    normalizedSearch
                  ) ||
                sessionDrillName
                  .toLowerCase()
                  .includes(
                    normalizedSearch
                  );

              return (
                matchesGroup &&
                matchesSearch
              );
            });

          if (
            playersList.length === 0
          ) {
            return null;
          }

          return {
            ...session,
            players: playersList,
          };
        })
        .filter(Boolean);
    }, [
      leaderboardFeed,
      searchTerm,
      activeTab,
      selectedGroup,
      selectedDrillType,
    ]);

  if (loading) {
    return (
      <div className="min-h-screen bg-slate-950 text-white flex items-center justify-center">
        <div className="text-center">
          <div className="text-lg font-semibold">
            Loading Campus Leaderboard...
          </div>

          <div className="text-sm text-slate-500 mt-2">
            Loading real-time performance metrics
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-950 text-white p-6">
      <div className="max-w-7xl mx-auto">

        {/* HEADER */}
        <div className="flex flex-col lg:flex-row lg:items-center lg:justify-between gap-4 mb-6">
          <div>
            <h1 className="text-2xl font-bold text-white">
              Campus Leaderboard
            </h1>

            <p className="text-sm text-slate-400 mt-1">
              Real-time performance metrics and
              session rankings
            </p>
          </div>

          <div className="flex flex-col sm:flex-row gap-3">
            <input
              type="text"
              value={searchTerm}
              onChange={(e) =>
                setSearchTerm(
                  e.target.value
                )
              }
              placeholder="Search athlete or drill..."
              className="bg-slate-900 border border-slate-800 text-sm rounded-lg px-3 py-2 text-slate-200 placeholder-slate-500 focus:outline-none focus:border-indigo-500"
            />

            <button
              type="button"
              onClick={() =>
                fetchLeaderboard(false)
              }
              disabled={isRefreshing}
              className="bg-slate-900 hover:bg-slate-800 border border-slate-800 text-sm font-medium px-4 py-2 rounded-lg transition disabled:opacity-50 disabled:cursor-not-allowed"
            >
              {isRefreshing
                ? "Refreshing..."
                : "Refresh"}
            </button>
          </div>
        </div>

        {/* TABS */}
        <div className="bg-slate-900 border border-slate-800 rounded-xl p-2 mb-6 flex flex-wrap gap-2">
          <button
            type="button"
            onClick={() =>
              setActiveTab("global")
            }
            className={`px-4 py-1.5 text-sm font-medium rounded-md transition ${
              activeTab === "global"
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:text-white"
            }`}
          >
            Global Rankings
          </button>

          <button
            type="button"
            onClick={() =>
              setActiveTab("group")
            }
            className={`px-4 py-1.5 text-sm font-medium rounded-md transition ${
              activeTab === "group"
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:text-white"
            }`}
          >
            Group Filter
          </button>
        </div>

        {/* FILTERS */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
          {activeTab === "group" && (
            <label className="block">
              <span className="block text-xs font-bold text-slate-400 mb-2">
                Squad
              </span>

              <select
                value={selectedGroup}
                onChange={(e) =>
                  setSelectedGroup(
                    e.target.value
                  )
                }
                className="w-full bg-slate-950 border border-slate-800 rounded-xl p-3 text-white focus:outline-none focus:border-indigo-500"
              >
                {availableGroups.map(
                  (group) => (
                    <option
                      key={group}
                      value={group}
                    >
                      {group}
                    </option>
                  )
                )}
              </select>
            </label>
          )}

          <label className="block">
            <span className="block text-xs font-bold text-slate-400 mb-2">
              Drill
            </span>

            <select
              value={selectedDrillType}
              onChange={(e) =>
                setSelectedDrillType(
                  e.target.value
                )
              }
              className="w-full bg-slate-950 border border-slate-800 rounded-xl p-3 text-white focus:outline-none focus:border-indigo-500"
            >
              <option value="all">
                All Drills
              </option>

              {AVAILABLE_DRILLS.map(
                (drill) => (
                  <option
                    key={drill.id}
                    value={drill.name}
                  >
                    {drill.label}
                  </option>
                )
              )}
            </select>
          </label>
        </div>

        {/* LEADERBOARD FEED */}
        {filteredSessions.length ===
        0 ? (
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-10 text-center">
            <div className="text-slate-300 font-medium">
              No performance records found
              matching your active filters.
            </div>

            <div className="text-sm text-slate-500 mt-2">
              Try changing the drill, group,
              or search filter.
            </div>
          </div>
        ) : (
          <div className="space-y-6">
            {filteredSessions.map(
              (session, sIdx) => {
                const sortedPlayers =
                  [...session.players].sort(
                    (a, b) =>
                      (
                        b.score ??
                        b.metric ??
                        b.performance ??
                        b.highest_ovr ??
                        b.ovr_score ??
                        0
                      ) -
                      (
                        a.score ??
                        a.metric ??
                        a.performance ??
                        a.highest_ovr ??
                        a.ovr_score ??
                        0
                      )
                  );

                const currentDrillName = session.drill_name || session.drill_id || "Completed Drill";

                return (
                  <div
                    key={
                      session.drill_id ||
                      session.drill_name ||
                      `session-${sIdx}`
                    }
                    className="bg-slate-900 border border-slate-800 rounded-xl overflow-hidden"
                  >
                    <div className="px-5 py-4 border-b border-slate-800 flex flex-col md:flex-row md:items-center md:justify-between gap-3">
                      <div>
                        <h2 className="text-lg font-semibold text-white">
                          {currentDrillName}
                        </h2>

                        <p className="text-sm text-slate-500 mt-1">
                          Session Date:{" "}
                          {session.date ||
                            todayDateStr}
                        </p>
                      </div>

                      <div className="text-sm text-slate-400">
                        {
                          session.players
                            .length
                        }{" "}
                        Athletes Ranked
                      </div>
                    </div>

                    <div className="overflow-x-auto">
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="border-b border-slate-800 text-left text-slate-500">
                            <th className="px-5 py-3 font-medium">
                              Rank
                            </th>

                            <th className="px-5 py-3 font-medium">
                              Athlete
                            </th>

                            <th className="px-5 py-3 font-medium">
                              Group
                            </th>

                            <th className="px-5 py-3 font-medium">
                              Score / Metric
                            </th>
                          </tr>
                        </thead>

                        <tbody>
                          {sortedPlayers.map(
                            (
                              player,
                              pIdx
                            ) => {
                              const playerId =
                                player.player_id ||
                                player.id ||
                                player.player_name ||
                                player.name;

                              const playerName =
                                player.player_name ||
                                player.name ||
                                "Unknown Athlete";

                              const playerGroup =
                                player.group_id ||
                                player.squad ||
                                "default_group";

                              const playerScore =
                                player.score ??
                                player.metric ??
                                player.performance ??
                                player.highest_ovr ??
                                player.ovr_score ??
                                0;

                              return (
                                <tr
                                  key={
                                    playerId
                                      ? `${sIdx}-${playerId}-${pIdx}`
                                      : `${sIdx}-${pIdx}`
                                  }
                                  onClick={() =>
                                    handlePlayerRowClick(
                                      playerId,
                                      player,
                                      currentDrillName
                                    )
                                  }
                                  className="border-b border-slate-800/70 hover:bg-slate-800/50 cursor-pointer transition"
                                >
                                  <td className="px-5 py-4 text-slate-400 font-medium">
                                    #{pIdx + 1}
                                  </td>

                                  <td className="px-5 py-4">
                                    <div className="font-medium text-white hover:text-indigo-400 underline transition">
                                      {playerName}
                                    </div>

                                    {playerId && (
                                      <div className="text-xs text-slate-500 mt-1">
                                        ID:{" "}
                                        {playerId}
                                      </div>
                                    )}
                                  </td>

                                  <td className="px-5 py-4 text-slate-400">
                                    {playerGroup}
                                  </td>

                                  <td className="px-5 py-4">
                                    <span className="font-semibold text-white">
                                      {playerScore}
                                    </span>
                                  </td>
                                </tr>
                              );
                            }
                          )}
                        </tbody>
                      </table>
                    </div>
                  </div>
                );
              }
            )}
          </div>
        )}
      </div>
    </div>
  );
}