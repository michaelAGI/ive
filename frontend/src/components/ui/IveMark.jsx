// The IVE mark: a prompt chevron, the stem and its cursor block. It is drawn
// inline so CSS can color each part (.ive-mark-* in index.css) and the mark
// follows the app theme and the selected terminal profile.
export default function IveMark({ className = '', size = 20 }) {
  return (
    <svg className={`ive-mark ${className}`.trim()} viewBox="0 0 256 256" width={size} height={size}
      aria-hidden="true" focusable="false" data-ive-mark>
      <g transform="translate(5 0)">
        <g className="ive-mark-chevron">
          <rect x="-9" y="-9" width="57.6" height="18" rx="9" transform="translate(72 128) rotate(45)" />
          <rect x="-9" y="-9" width="57.6" height="18" rx="9" transform="translate(72 184) rotate(-45)" />
        </g>
        <rect className="ive-mark-stem" x="138" y="114" width="40" height="84" rx="6" />
        <rect className="ive-mark-cursor" x="138" y="54" width="40" height="46" rx="6" />
      </g>
    </svg>
  )
}
