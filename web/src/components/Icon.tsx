export default function Icon({
  name,
  size = 18,
}: {
  name: "library" | "discover" | "assistant" | "tasks" | "notes" | "settings" | "plus" | "refresh";
  size?: number;
}) {
  const paths = {
    library: (
      <>
        <path d="M3 4h7l2 2 2-2h7v15h-7l-2 2-2-2H3Z" />
        <path d="M12 6v15" />
      </>
    ),
    discover: (
      <>
        <circle cx="10.5" cy="10.5" r="6.5" />
        <path d="m16 16 5 5" />
      </>
    ),
    assistant: (
      <>
        <path d="m12 2 3 7 7 3-7 3-3 7-3-7-7-3 7-3Z" />
      </>
    ),
    tasks: (
      <>
        <rect x="5" y="4" width="14" height="18" rx="2" />
        <path d="M9 4V2h6v2M9 10h6M9 14h6M9 18h4" />
      </>
    ),
    notes: (
      <>
        <path d="M5 3h9l5 5v13H5Z" />
        <path d="M14 3v5h5" />
        <path d="M8.5 12.5h7M8.5 16h4.5" />
      </>
    ),
    settings: (
      <>
        <circle cx="12" cy="12" r="3" />
        <path d="m9 3-1 3-3 1-2 3 2 2-1 3 3 2 3-1 2 3 3-1 1-3 3-1 2-3-2-2 1-3-3-2-3 1-2-3Z" />
      </>
    ),
    plus: <path d="M12 5v14M5 12h14" />,
    refresh: <path d="M20 10a8 8 0 1 0 .1 4M20 4v6h-6" />,
  };
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name]}
    </svg>
  );
}
