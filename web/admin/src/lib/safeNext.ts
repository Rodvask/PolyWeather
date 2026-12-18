function decodePercent(value: string): string {
  return value.replace(/(?:%[0-9A-Fa-f]{2})+/g, (sequence) => {
    try {
      return decodeURIComponent(sequence);
    } catch {
      return sequence;
    }
  });
}

export function safeNext(value: string | null): string {
  if (!value) return "/";
  const decoded = decodePercent(value);
  if (decoded.includes("\\")) return "/";
  for (let index = 0; index < decoded.length; index += 1) {
    if (decoded.charCodeAt(index) < 32) return "/";
  }
  if (!decoded.startsWith("/") || decoded.startsWith("//")) return "/";
  return value;
}
