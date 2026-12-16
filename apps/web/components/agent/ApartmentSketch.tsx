/** 시작 화면용 제도 삽화. 주소와 무관한 가상의 평면이며 선택 도면에는 쓰지 않는다. */
export function ApartmentSketch() {
  return (
    <svg
      className="chat-start__sketch"
      viewBox="0 0 242 204"
      fill="none"
      stroke="currentColor"
      strokeLinejoin="round"
      aria-hidden
      focusable="false"
    >
      <g strokeWidth="0.9" opacity=".52">
        {/* 치수선과 기준점 */}
        <path d="M10 9H206M16 3v13m82-13v13m102-13v13M224 17v169m-12-163h19m-19 76h19m-19 80h19" />
        <path d="M13 12l6-6m76 6 6-6m96 6 6-6m18 20 6-6m-6 82 6-6m-6 86 6-6" />
      </g>
      <path fill="var(--mantine-color-jippin-1)" stroke="none" d="M98 100h102v79H98z" />
      <g strokeWidth="1.15" opacity=".82">
        {/* 침대와 전실, 욕실, 주방 */}
        <rect x="22" y="37" width="48" height="52" rx="2" />
        <rect x="25" y="40" width="12" height="21" rx="2" />
        <rect x="25" y="65" width="12" height="21" rx="2" />
        <path d="M41 37v52m3-52v52" />
        <path d="M105 75h16v10h-16zM109 75v-3h8v3m-10 12v10m9-10v10" />
        <rect x="146" y="25" width="26" height="35" rx="4" />
        <path d="M145 64h54M176 26h20v11h-20z" />
        <ellipse cx="186" cy="51" rx="7" ry="9" />
        <path d="M22 113v41h61v-11H34v-30zM29 143H23m9 8H22" />
        <rect x="41" y="145" width="16" height="7" rx="1" />
        <path d="M25 117h6v11h-6z" />
        <rect x="49" y="110" width="30" height="18" rx="3" />
        <path d="M52 109v-5h9v5m5 0v-5h9v5m-23 20v5h9v-5m5 0v5h9v-5" />
        {/* 거실 가구와 창틀 */}
        <rect x="105" y="111" width="22" height="52" rx="4" />
        <path d="M111 111v52m0-35h16m-16 17h16" />
        <rect x="139" y="124" width="18" height="28" rx="6" />
        <path d="M188 116h7v42h-7zM26 21h45v4H26zm114 156h48v4h-48zm-26 0h26v4h-26zM33 177h41v4H33z" />
        <path d="M98 70H71a27 27 0 0 0 27 27m45-10h22a22 22 0 0 0-22-22M20 100h25m4 0h29" />
        <path d="M106 23v25a25 25 0 0 0 25-25" />
      </g>
      <g strokeWidth="4.5" strokeLinecap="square" strokeLinejoin="miter">
        <path d="M24 23h-8v156h15m42-156h31m29 0h67v156h-10M76 179h36" />
        <path d="M98 23v45m0 31h-16m-42 0H16m127-76v40m0 26v10h57" strokeWidth="3.4" />
        <path d="M98 137v42M16 158h65" strokeWidth="3" />
      </g>
      <path d="M98 100v35" strokeWidth="1.5" strokeDasharray="3 3" />
      <path d="M30 194h173M98 187v13m102-13v13m-105-3 6-6m96 6 6-6" opacity=".5" />
    </svg>
  );
}
