import { API_BASE_URL } from "../apiConfig";

export const AVAILABLE_DRILLS = [
    { id: 'pass_support', name: '3ss & Support', label: '3-Player Pass & Support Rotation' },
    { id: 'dribbble_pass', name: 'dribbble_pass', label: 'Dribble & Pass Drill' },
    { id: 'ribbling_pass', name: 'ribbling & Pass', label: 'Dribbling & Pass' },
    { id: 'ft_foot_outside_cut', name: 'ft_foot_outside_cut', label: 'Left Foot Outside Cut Slalom' },
    { id: 'ft_foot_slalom', name: 'ft_foot_slalom', label: 'Foot Slalom' },
    { id: 'outside_cut', name: 'Coach Tamal: Outside Cut & Vision', label: 'Coach Tamal: Outside Cut & Vision' },
    { id: 'cone_dribble', name: 'Clean Cone Dribble & Posture', label: 'Clean Cone Dribble & Posture' },
    { id: 'weak_foot', name: 'Weak Foot Proficiency', label: 'Weak Foot Proficiency' },
    { id: 'left_right_combo', name: 'Left-Right Foot Combination', label: 'Left-Right Foot Combination' },
    { id: 'dribbling', name: 'Dribbling & Close Control', label: 'Dribbling & Close Control' },
    { id: '3_players_drill_1', name: '3-Player Side-Swap Drill', label: '3-Player Side-Swap Drill' },
    { id: 'give_and_go', name: 'Give & Go (Pass & Move)', label: 'Give & Go (Pass & Move)' },
    { id: 'saq', name: 'SAQ (Speed, Agility, Quickness)', label: 'SAQ (Speed, Agility, Quickness)' },
    { id: 'line_breaker', name: 'Penetration Line-Breaker Pass', label: 'Penetration Line-Breaker Pass' },
    { id: 'overlapping_run', name: 'Overlapping Run', label: 'Overlapping Run' },
    { id: 'ssg_attacking', name: '1v1 / SSG Attacking', label: '1v1 / SSG Attacking' },
    { id: 'ssg_defending', name: '1v1 / SSG Defending', label: '1v1 / SSG Defending' },
    { id: 'takeover', name: 'Take Over Crossover', label: 'Take Over Crossover' },
    { id: 'shooting', name: 'Shooting Precision', label: 'Shooting Precision' },
    { id: 'relay_dribble_pass', name: 'Relay Dribble & Open-Body Pass', label: 'Relay Dribble & Open-Body Pass' }
];

export const DRILL_RULES = {
    pass_support: {
        groupSize: 3,
        rules: [
            "Player enters tracking zone",
            "Player approaches cone / support lane",
            "Pass accuracy & support movement meet drill criteria",
            "Drill completed within time limit"
        ]
    },
    ft_foot_outside_cut: {
        groupSize: 1,
        rules: [
            "Player enters tracking zone",
            "Player approaches cone",
            "Left-foot outside cut executed cleanly",
            "Close ball control maintained through cut",
            "Drill completed within time limit"
        ]
    },
    outside_cut: {
        groupSize: 1,
        rules: [
            "Player enters tracking zone",
            "Player approaches cone",
            "Outside cut & scanning/vision check performed",
            "Drill completed within time limit"
        ]
    }
};

export async function pollDrillResult(
    jobId,
    { onProgress, intervalMs = 2000, maxAttempts = 90 } = {}
) {
    if (!jobId) {
        throw new Error("Missing drill job ID.");
    }

    for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
        const res = await fetch(`${API_BASE_URL}/api/drill-result/${encodeURIComponent(jobId)}`, {
            cache: "no-store",
        });

        if (!res.ok) {
            throw new Error(`Failed to fetch drill status (${res.status}).`);
        }

        const data = await res.json();
        const status = String(data.status || "").toLowerCase();

        if (onProgress) {
            onProgress(data, attempt);
        }

        if (status === "completed" || status === "complete" || status === "done") {
            return data;
        }

        if (status === "failed" || status === "error") {
            throw new Error(data.error || data.message || "Drill analysis failed.");
        }

        await new Promise((resolve) => setTimeout(resolve, intervalMs));
    }

    throw new Error("Timed out waiting for drill analysis result.");
}