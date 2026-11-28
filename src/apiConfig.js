const envBase = (import.meta.env?.VITE_API_URL || "").trim().replace(/\/+$/, "");
export const API_BASE_URL = envBase || "https://campus-league-mmo7.onrender.com";