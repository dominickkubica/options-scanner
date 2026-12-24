// The app's icons, drawn on one 24 unit grid at one stroke weight.
//
// Inline paths rather than an icon package: a dozen shapes do not justify a dependency,
// and `currentColor` lets each one follow the state of the button it sits in.

const PATHS = {
  home: "M4 11.5 12 5l8 6.5M6 10v9h12v-9M10 19v-5h4v5",
  browse: "M4 5h7v6H4zM13 5h7v6h-7zM4 13h7v6H4zM13 13h7v6h-7z",
  bitcoin: "M8 5v14M8 5h6a3.4 3.4 0 0 1 0 6.8H8M8 11.8h6.8a3.6 3.6 0 0 1 0 7.2H8M10.5 2.8V5M13.5 2.8V5M10.5 19v2.2M13.5 19v2.2",
  ideas: "M9.5 18h5M10.5 21h3M12 3a6 6 0 0 0-3.6 10.8c.7.6 1.1 1.3 1.1 2.2h5c0-.9.4-1.6 1.1-2.2A6 6 0 0 0 12 3z",
  backtest: "M4 12a8 8 0 1 0 2.6-5.9M4 4.5V9h4.5M12 8v4.5l3 1.8",
  positions: "M4 8h16v11H4zM9 8V5.5h6V8M4 13h16",
  journal: "M6 4h12v16H6zM9 9h6M9 12.5h6M9 16h3.5",
  search: "M11 5a6 6 0 1 0 0 12 6 6 0 0 0 0-12zM15.5 15.5 20 20",
  refresh: "M20 11.5a8 8 0 0 0-14-4.4L4 9M4 4.5V9h4.5M4 12.5a8 8 0 0 0 14 4.4l2-1.9M20 19.5V15h-4.5",
  menu: "M4 7h16M4 12h16M4 17h16",
};

export default function Icon({ name, size = 18 }) {
  return (
    <svg
      className="icon"
      viewBox="0 0 24 24"
      width={size}
      height={size}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
