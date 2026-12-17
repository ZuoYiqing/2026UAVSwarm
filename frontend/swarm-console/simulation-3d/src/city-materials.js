// Surface IDs are packed alongside the ENU position. The same mesh serves all light presets.
export const paint = {
  glass: ["#47758b", "#648490", "#637079", "#405467"],
  homes: ["#cdc4ac", "#abafab", "#dfdac9", "#999791"],
  brick: ["#a98271", "#ac907d", "#c39f83", "#9f8780"],
  crowns: ["#316465", "#237373"],
  water: "#246181",
  land: "#66894c",
  meadow: "#739452",
  paving: "#aaa99d",
  asphalt: "#45474b",
  roof: "#838889",
  canopy: ["#335b37", "#4c733b", "#759047", "#2b5e4c"],
  whiteLight: "#ddf5ff",
  lantern: "#ff6239",
  amber: "#ffbf5e",
  jade: "#39ffe0",
  sky: "#b6c9de",
};

export function surfaceId(color) {
  if (paint.glass.includes(color)) return 1;
  if (paint.homes.includes(color) || paint.brick.includes(color)) return 2;
  if (paint.crowns.includes(color)) return 3;
  if (color === paint.water) return 4;
  if ([paint.land, paint.meadow].includes(color)) return 5;
  if (paint.canopy.includes(color)) return 6;
  if (color === paint.asphalt) return 7;
  if ([paint.paving, paint.roof].includes(color)) return 8;
  if ([paint.whiteLight, paint.lantern, paint.amber, paint.jade].includes(color)) return 9;
  if (color === paint.sky) return 10;
  return 0;
}
