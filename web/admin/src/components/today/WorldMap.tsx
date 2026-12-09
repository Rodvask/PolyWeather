/// <reference types="vite/client" />
import { useState } from "react";
import { eventStatusLabel } from "@/components/ui";
import { STATION_STATES, type MapStation } from "./model";
import worldLand from "./world-land.svg";

// world-land.svg covers 84°N..58°S of an equirectangular projection.
const TOP_LAT = 84;
const SPAN_LAT = 142;

function position(station: MapStation) {
  return { left: `${((station.lon + 180) / 360) * 100}%`, top: `${((TOP_LAT - station.lat) / SPAN_LAT) * 100}%` };
}

/** Stations as dots on a land outline, coloured by their most actionable state. */
export function WorldMap({
  stations,
  selectedCity,
  onSelect,
}: {
  stations: MapStation[];
  selectedCity: string | null;
  onSelect: (city: string) => void;
}) {
  const [hover, setHover] = useState<MapStation | null>(null);
  const labels = Object.fromEntries(STATION_STATES.map((item) => [item.state, item.label]));
  return (
    <div className="world">
      <div className="world-map">
        <div className="world-land" style={{ maskImage: `url(${worldLand})`, WebkitMaskImage: `url(${worldLand})` }} />
        {stations.map((station) => (
          <button
            key={station.station_id}
            type="button"
            className={`world-dot state-${station.state}${selectedCity === station.city ? " selected" : ""}`}
            style={position(station)}
            aria-label={`${station.city} (${station.icao}): ${labels[station.state]}`}
            onMouseEnter={() => setHover(station)}
            onMouseLeave={() => setHover(null)}
            onFocus={() => setHover(station)}
            onBlur={() => setHover(null)}
            onClick={() => onSelect(station.city)}
          />
        ))}
        {hover ? (
          <div className={`world-tip${hover.lon > 90 ? " flip" : ""}`} style={position(hover)}>
            <strong>{hover.city}</strong> <span className="mono muted">{hover.icao}</span>
            <div>{labels[hover.state]}</div>
            {hover.events.length ? (
              <div className="muted">
                {hover.events.map((event) => `${event.target_date.slice(5)} ${eventStatusLabel(event.status)}`).join(" · ")}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      <div className="world-legend">
        {STATION_STATES.map((item) => (
          <span key={item.state} title={item.title}>
            <i className={`world-key state-${item.state}`} />
            {item.label} <strong className="mono">{stations.filter((s) => s.state === item.state).length}</strong>
          </span>
        ))}
      </div>
    </div>
  );
}
