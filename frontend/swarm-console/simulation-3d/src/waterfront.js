import { BoxGeometry, IcosahedronGeometry } from "three";
import { riverNorth, seededRandom, terrainHeight } from "./city-layout.js";
import { paint as P } from "./city-materials.js";

// Scenery only. None of these shapes are navigation targets or collision data.
const B = "buildings", T = "transport";
const tau = Math.PI * 2;
const sides = [-1, 1];
const tower = [135, 630];
const marketY = -374;
const clamp = x => Math.min(1, Math.max(0,x));

export function landscape() {
  // Keep the original 40 m sampling around the campus; spend fewer vertices on distant ridges.
  const axis = (min, max, step) => Array.from({ length: 1+(max-min)/step }, (_,i) => min+i*step);
  const xs = [...axis(-1800,2400,40), ...axis(2480,10000,80)];
  const ys = [...axis(-10000,-2080,80), ...axis(-2000,2000,40), ...axis(2080,10000,80)];
  function elevation(x,y) {
    const r = Math.hypot(x*.83,y);
    const ridge = clamp((r-2340)/1950);
    const rough = Math.sin(x/92+y/48)*27 + Math.cos(y/31-x/51)*17 + Math.sin(x/17+y/19)*14;
    const mountain = 325 + 120*Math.sin(x/480+y/750) + 84*Math.sin(x/276-y/411)
      + 60*Math.cos(x/178+y/140) + 30*Math.sin(y/82+x/66) + rough*.55;
    const estuary = clamp((x+1710-38*Math.sin(y/160)-34*Math.cos(y/79))/75);
    const valley = clamp(Math.abs(y-riverNorth(x))/350);
    return -2-16*(1-estuary) + estuary*(terrainHeight(x,y)+ridge*valley*mountain);
  }
  return { xs, ys, elevation };
}

function bambooTower({ add, box, cylinder, line }) {
  const [x,y] = tower;
  function tier(z, height, foot, rim, tint) {
    const mesh = new BoxGeometry(foot,foot,height);
    const pos = mesh.attributes.position;
    for (let i=0; i<pos.count; i++) {
      if (pos.getZ(i)>0) pos.setXY(i,pos.getX(i)*rim/foot,pos.getY(i)*rim/foot);
    }
    mesh.computeVertexNormals();
    mesh.translate(x,y,z+height/2);
    add(B,tint,mesh);
    for (const a of sides) for (const b of sides) {
      line(B,P.crowns[0],[x+a*foot/2,y+b*foot/2,z],[x+a*rim/2,y+b*rim/2,z+height],1.25);
      for (const u of [.24,.68]) {
        line(B,P.crowns[1],[x+a*u*foot/2,y+b*foot/2,z],[x+a*u*rim/2,y+b*rim/2,z+height],.73);
        line(B,P.crowns[1],[x+a*foot/2,y+b*u*foot/2,z],[x+a*rim/2,y+b*u*rim/2,z+height],.73);
      }
    }
    const cap = z+height;
    box(B,P.crowns[0],x,y,cap-2,rim+2,rim+2,2);
    box(B,P.jade,x,y,cap-.9,rim+3,rim+3,.85);
  }
  box(B,P.glass[2],x,y,0,156,134,18);
  box(B,P.roof,x,y,18,160,138,3);
  tier(21,99,93,60,P.crowns[0]);
  for(let i=0;i<8;i++) tier(120+i*36,36,51,65,P.crowns[1]);
  for(let i=0;i<4;i++) tier(408+i*9,9,39-i*5,41-i*5,P.crowns[0]);
  cylinder(B,P.crowns[1],x,y,444,10,20,6,12);
  cylinder(B,P.whiteLight,x,y,464,2.6,43,1);
  cylinder(B,P.lantern,x,y,507,1.6,1);
  for(const side of sides) {
    for(const z of [117,405]) {
      line(B,P.amber,[x,y+side*31,z],[x,y+side*34,z],5);
      line(B,P.amber,[x+side*31,y,z],[x+side*34,y,z],5);
    }
  }
}

const signs = ["古早茶行","海風小館","芋圓甜品","老街藥舖","胡椒餅店","豆花冰室","島嶼旅店","夜市小吃"];
export const marketSigns = [
  { text:"河燈夜市", position:[-89.1,marketY,8.6], color:"#ffd273" },
  ...signs.map((text,i) => ({
    text, position:[-84+Math.floor(i/2)*12,marketY+(i%2?1:-1)*6.25,6.5+i%3],
    color:["#ff5e52","#75fff0","#ffd955","#ff9fc3"][i%4], vertical:true,
  })),
];

function nightMarket({add,box,cylinder,line}, random) {
  const y = marketY;
  const red = "#a51e1a";
  box(T,P.asphalt,14,y,-.4,315,31,1);
  for (const s of sides) {
    // Paifang columns, stepped eaves, and upturned ridge ends.
    for (const dy of [5,9.2]) {
      const z = dy === 5 ? 11 : 8;
      cylinder(B,red,-88,y+s*dy,0,.48,z);
      cylinder(B,P.amber,-88,y+s*dy,z-2,.58,.3);
      box(B,P.crowns[0],-88,y+s*dy,z-.5,3,5,.45);
      line(B,P.amber,[-88,y+s*dy,z-.3],[-88,y+s*(dy+3),z+.6],.14);
    }
    box(B,red,-88,y+s*7,6,1,4,1.5);
    box(B,P.amber,-88,y+s*7,7.4,1.3,5,.25);
    for (const dy of [4.9,9.15]) {
      for (const z of [1,2,4,5.8]) cylinder(B,P.amber,-88,y+s*dy,z,.5,.09);
      box(B,P.lantern,-88.5,y+s*dy,1,.12,.14,5.3);
    }
    for(let i=0;i<27;i++) {
      const x=-82+i*9, h=11+Math.floor(random()*6)*3;
      box(B,P.brick[i%4],x,y+s*16,0,8.95,16,h);
      box(B,P.roof,x,y+s*16,h,9,16.5,.6);
      cylinder(B,P.roof,x,y+s*14,h+1,1.4,2.5);
      for (let z=4;z<h-2;z+=3.25)
        box(B,P.roof,x,y+s*7.4,z,8.9,1.5,.34);
      box(B,i%3 ? P.amber : P.whiteLight,x,y+s*7.75,1,8,.28,2.3);
      for(const dx of [-2.2,2.2]) {
        const shade = [red,P.crowns[1],P.amber,P.lantern][Math.floor(random()*4)];
        box(B,red,x+dx,y+s*6.3,.5,4.1,2.9,1.1);
        const banner = i%3 ? P.amber : P.whiteLight;
        for(let n=-2;n<=2;n++) {
          const a=x+dx+n*.76;
          cylinder(B,i%2?P.roof:shade,a,y+s*5.25,1.76,.27,.17,.35);
          if ((n+i)%2===0) cylinder(B,banner,a,y+s*4.55,2.72,.105,.55);
        }
        box(B,P.roof,x+dx,y+s*6.3,1.6,4.25,3,.14);
        box(B,i%3 ? P.crowns[0] : red,x+dx,y+s*6.2,3.3,4.4,3.9,.5);
        box(B,P.amber,x+dx,y+s*4.24,3.26,4.3,.15,.1);
        for(const sign of sides) cylinder(B,P.roof,x+dx+sign*1.95,y+s*4.95,1.7,.05,1.65);
      }
    }
  }
  // Small static street figures use an independent seed and never enter the vehicle layer.
  const crowd = seededRandom(906);
  for (let i=0;i<110;i++) {
    const x=-86+crowd()*142;
    const py=y+(i%2?1:-1)*(.65+crowd()*3.28);
    const size=.85+crowd()*.22;
    const shirt=[P.homes[1],P.crowns[0],red,P.roof,P.homes[2]][i%5];
    const trousers=P.glass[3];
    cylinder(B,shirt,x,py,.6+.72*size,.235,.68*size,.21);
    for(const s of sides){
      line(B,trousers,[x,py+s*.1,.65+.72*size],[x+s*.12,py+s*.12,.65],.089);
      line(B,shirt,[x,py+s*.21,.59+1.28*size],[x+s*.15,py+s*.26,.61+.76*size],.064);
    }
    const head=new IcosahedronGeometry(.163*size,0);
    head.scale(1,1,1.18).translate(x,py,.6+1.55*size);
    add(B,P.brick[2],head);
    cylinder(B,trousers,x,py,.6+1.57*size,.168*size,.153*size,.12);
    if (i%4===0) box(B,P.homes[1],x+.18,py+.29,.6+.44*size,.24,.18,.3);
  }
  box(B,red,-88,y,7.2,1.8,11,3);
  for(let i=-8;i<=8;i++) {
    line(B,P.crowns[1],[-90.1,y+i*.78,10.15],[-88.48,y+i*.66,11.5],.13);
  }
  for(let i=0;i<4;i++) {
    box(B,P.crowns[0],-88,y,10+i*.35,4-i*.75,14-i,.36);
    box(B,i%2 ? P.amber : P.lantern,-90+i*.375,y,10+i*.35,.14,14-i,.09);
  }
  for(const z of [7.25,10]) box(B,P.amber,-88,y,z,2.05,12,.16);
  for(let x=-84;x<120;x+=9) {
    for(const s of sides) line(B,P.roof,[x,y,5.7],[x,y+s*8,7.8],.04);
    for(let i=-3;i<=3;i++) {
      const z = 5.25+Math.abs(i)*.44;
      const lantern = new IcosahedronGeometry(.44,1);
      lantern.scale(1,1,1.24).translate(x,y+i*1.65,z);
      add(B,i%3?P.lantern:P.amber,lantern);
      cylinder(B,P.amber,x,y+i*1.65,z-.72,.06,.34);
    }
  }
}

function footbridge({ribbon,line,box}) {
  const x=-135,y=riverNorth(x);
  const point = (i,side=0) => [x+side*6+9*Math.sin(i*Math.PI), y+96*i, 1+7*(1-i*i)];
  const span = Array.from({length:49},(_,i)=>point(i/24-1));
  ribbon(T,P.paving,span,13);
  for(const side of sides) {
    for(let i=-24;i<24;i++) {
      const arch = j => [x+side*8, y+j*3.6, 2+35*(1-(j/24)**2)];
      line(T,"#ce3825",arch(i),arch(i+1),1.18);
      const rim = j => {const p = arch(j); p[2]+=1.15; return p;};
      line(T,P.lantern,rim(i),rim(i+1),.27);
      if(i%3===0) line(T,P.roof,arch(i),point(i/24,side),.13);
    }
    box(T,P.paving,x,y+side*94,0,24,16,1.6);
  }
}

function marina({box,cylinder,line,add},random) {
  for(const s of sides) {
    const y = -550+s*235;
    box(T,P.paving,-1870,y,-5,476,18,8);
    cylinder(B,P.homes[2],-2100,y,3,6,26,3.8,14);
    cylinder(B,P.lantern,-2100,y,29,4.8,5);
    cylinder(B,P.whiteLight,-2100,y,34,4,4);
    cylinder(B,P.brick[0],-2100,y,38,5,4,.5);
    for(let i=0;i<5;i++) {
      const x = -1740-i*65;
      box(T,P.roof,x,y-s*50,-4,6,100,5);
      for (let j=0; j<4; j++) {
        const py = y-s*(26+j*21), px=x-17;
        box(B,P.homes[2],px,py,-4,23,7,4.6);
        box(B,j%2?P.crowns[1]:P.brick[0],px-3,py,.6,9,6,3.3);
        box(B,P.whiteLight,px-3,py,3.9,10,6.5,.5);
        cylinder(B,P.roof,px+3,py,.6,.18,9+random()*11);
      }
    }
  }
  for (let i=0;i<8;i++) {
    const g=new IcosahedronGeometry(1,6);
    g.scale(400+random()*580,400+random()*500,120+random()*210);
    const pos = g.attributes.position;
    for (let n=0;n<pos.count;n++) {
      const x=pos.getX(n),y=pos.getY(n);
      pos.setZ(n,pos.getZ(n) * (.76+.22*Math.sin(y/210+x/190)+.18*Math.sin(y/89-x/210)+.1*Math.cos(x/62)));
    }
    g.computeVertexNormals();
    g.translate(-4700-random()*1800,-4200+i*1310,-61);
    add("terrain",P.land,g);
  }
  // A fan of stays on the seawall.
  for(let i=-8;i<=8;i++)
    line(T,P.whiteLight,[-1740,-860,59],[-1740,-860+10*i,7],.18);
  line(T,P.homes[2],[-1740,-883,0],[-1740,-860,62],2.4);
  box(T,P.paving,-1740,-860,5,11,172,2);
}

export function addWaterfront(tools) {
  const {box,tree} = tools;
  const random = seededRandom(101);
  bambooTower(tools);
  nightMarket(tools,random);
  footbridge(tools);
  marina(tools,random);
  let buildings = 55;
  // The outer belt only supplies parallax and density beyond the modelled blocks.
  for(let ix=-23;ix<=38;ix++) for(let iy=-32;iy<=32;iy++) {
    const x=ix*68, y=iy*68;
    if ((Math.abs(x)<1420 && y>-1140 && y<1090) ||
        Math.abs(y-riverNorth(x))<127 || Math.abs(y+775)<80 || Math.abs(y+1100)<38 || Math.abs(y-1050)<38 || terrainHeight(x,y)>4 ||
        Math.hypot(x*.83,y)>2260 || random()<.13) continue;
    const high = random()<.15;
    const h=high ? 52+random()*117 : 9+random()*42;
    const w = 22+random()*30;
    box(B,(high?P.glass:P.homes)[(ix+iy)&3],x,y,-2,w,28+random()*24,h);
    box(B,P.roof,x,y,h-2,w*.44,18,5);
    buildings++;
  }
  // Lower-rise infill between the foothills and the high-rise district.
  for(let i=-21;i<=3;i++) for(let j=4;j<=16;j++) {
    const x=i*64,y=j*64;
    if (terrainHeight(x,y)>3 || (x>-280 && y<490) || (x>-246 && y>=560 && y<=724) ||
        [490,770,1050].some(v=>Math.abs(y-v)<37) ||
        [-1380,-1100,-820,-540,-280,260].some(v=>Math.abs(x-v)<37)) continue;
    box(B,P.homes[(i+j)&3],x,y,-2,34,36,13+random()*34);
    buildings++;
  }
  for(let i=0;i<4;i++){
    const x=-200+i*67;
    box(B,P.glass[i],x,621,0,54,70,70+i*29);
    box(B,P.glass[i],x,621,70+i*29,46,52,14);
    buildings++;
  }
  for(let i=-12;i<=12;i++) {
    for(const side of sides) tree(i*16,-235+side*36,0,.86+random()*.32);
  }
  for(const y of [-1100,-775,-300,210,490]) {
    const deck = y===-775 ? 24.1 : .7;
    for(let i=-35;i<=35;i++){
      const x=36*i;
      if (terrainHeight(x,y)>1.8) continue;
      const side=i%2===0?1:-1;
      const py=y+side*12;
      box(T,P.roof,x,py,deck,.22,.22,8);
      box(T,P.amber,x,py-side*1.4,deck+8,.73,3.6,.47);
    }
    const z=deck;
    for(let x=-1260;x<1380;x+=27) {
      if (terrainHeight(x,y)>2) continue;
      const s=random()<.5?-1:1;
      const py=y+s*(random()<.5?4:8);
      const px=x+random()*14;
      box(T,P.roof,px,py,z,5,2,1.5);
      box(T,s<0?P.lantern:P.whiteLight,px+2,py,z+.5,1.1,2,.66);
    }
  }
  return buildings;
}
