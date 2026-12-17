// ENU metres. Work directly in display space to keep colours consistent with
// Cesium's unlit overlays. Twilight is a visual preset, not the mission clock.
in vec3 v_positionEC;
in vec3 v_normalEC;
in vec4 v_color;
in vec4 v_local;
uniform float u_twilight;

float hash21(vec2 p) {
    vec3 q = fract(p.xyx * vec3(.1031, .1030, .0973));
    q += dot(q, q.yzx + 33.33);
    return fract((q.x + q.y) * q.z);
}
float noise2(vec2 p) {
    vec2 cell = floor(p);
    vec2 t = fract(p);
    t = t*t*(3.-2.*t);
    return mix(mix(hash21(cell),hash21(cell+vec2(1,0)),t.x),
               mix(hash21(cell+vec2(0,1)),hash21(cell+1.),t.x),t.y);
}
float fbm(vec2 p) {
    return .52*noise2(p) + .27*noise2(p*2.15+8.) + .14*noise2(p*4.6) + .07*noise2(p*10.3);
}

vec3 sun() { return normalize(vec3(-.76,.64,mix(.48,.07,min(u_twilight*1.8,1.)))); }
vec3 lightPalette(vec3 day, vec3 late, vec3 night) {
    return mix(mix(day, late, min(1.,u_twilight*2.)),night,max(0.,u_twilight*2.-1.));
}
vec3 horizon(vec3 ray) {
    float west = pow(max(dot(ray,sun()),0.),4.);
    vec3 haze = lightPalette(vec3(.83,.9,.96),vec3(1.,.66,.49),vec3(.37,.42,.7));
    return haze + west * lightPalette(vec3(.15,.08,.03),vec3(.33,.17,.04),vec3(.32,.13,.07));
}
vec3 sky(vec3 ray) {
    float h = max(ray.z,0.);
    float s = max(dot(ray, sun()),0.);
    vec3 top = lightPalette(vec3(.15,.48,.83),vec3(.07,.18,.45),vec3(.012,.025,.112));
    vec3 air = mix(horizon(ray),top,1.-exp(-4.7*h));
    vec2 uv = ray.xy / (.08+h);
    float clouds = smoothstep(.41,.82,fbm(uv*vec2(1.3,2.5)+fbm(uv*.8)*.45));
    vec3 mist = lightPalette(vec3(1.), vec3(1.,.74,.61),vec3(.15,.19,.31));
    air = mix(air,mist, clouds * smoothstep(.015,.18,h)*.85);
    float disc = smoothstep(.99990,.99994,s);
    return air + vec3(1.,.72,.36)*(disc+.34*pow(s,95.)+.24*pow(s,480.))*(1.-smoothstep(.6,1.,u_twilight));
}

vec3 facade(vec3 p, vec3 n, vec3 ray, vec3 base, float kind, float lowLight) {
    bool masonry = kind == 2.;
    bool bamboo = kind == 3.;
    float across = abs(n.x) > .71 ? p.y : p.x;
    float depth = abs(n.x) > .71 ? p.x : p.y;
    vec2 uv = vec2(across / (masonry ? 3.5 : 2.35), p.z / (masonry ? 3.25 : 4.05));
    vec2 cell = floor(uv);
    vec2 q = abs(fract(uv)-.5);
    vec2 aa = clamp(fwidth(uv)*.48,vec2(.012),vec2(.42));
    vec2 size = masonry ? vec2(.31,.295) : vec2(.465,.40);
    vec2 pane = 1.-smoothstep(size-aa,size+aa,q);
    float window = pane.x*pane.y;
    float seed = floor(depth*.12);
    float room = hash21(cell+seed);
    float floorTint = hash21(vec2(seed,cell.y));
    float face = .68+.46*max(dot(n,sun()),0.)+.12*n.x;
    float edge = 1.-clamp(dot(-ray,n),0.,1.);
    vec3 wall = base * face * (1.-.77*lowLight);
    vec3 refl = reflect(ray,n);
    float ridge = .14*noise2(vec2(floor(refl.x*27.+refl.y*15.),seed));
    float skyPart = smoothstep(-.56,.15,refl.z-ridge+.00083*p.z);
    vec3 tint = bamboo ? vec3(.08,.49,.50) : (masonry ? vec3(.21,.32,.4) : base);
    vec3 skyHue = mix(tint, horizon(refl), .20 + .32*edge);
    vec3 glass = mix(tint*.49, skyHue,skyPart);
    if (bamboo) glass += vec3(.01,.1,.13)*(.5+.5*n.x);
    float spec = pow(max(dot(refl,sun()),0.),7.);
    glass += vec3(.55,.285,.11)*spec;
    glass *= (.74+room*.17+floorTint*.22)*(1.-.78*lowLight);
    glass += vec3(1.,.72,.4)*pow(max(dot(refl,sun()),0.),64.)*(1.-lowLight)*.8;
    float lit = smoothstep(.67,.79,room*.75+floorTint*.42);
    float stripe = fract(uv.x*2.);
    float mullion = smoothstep(.02,.06,min(stripe,1.-stripe));
    glass *= mix(.6+.4*mullion,1.,smoothstep(.05,.27,aa.x));
    vec3 light = mix(vec3(1.0,.59,.20),vec3(1.,.92,.68),fract(room*13.));
    if (floorTint < .52) light = vec3(.55,.86,1.);
    glass = mix(glass,light,lit * (.10+lowLight*.85) * (.67+.33*room));
    float fade = smoothstep(.34,1.25,max(fwidth(uv).x,fwidth(uv).y));
    vec3 result = mix(wall,glass,window);
    vec3 average = mix(wall,tint*(1.-lowLight*.65)+vec3(.17,.12,.085)*lowLight,masonry?.41:.77);
    result = mix(result, mix(result,average,.59),fade);
    if (bamboo) result += vec3(.04,.12,.15) * (1.-.65*lowLight);
    return result * (.63+.37*smoothstep(0.,35.,p.z));
}

vec3 waves(vec3 p, vec3 ray, float lowLight) {
    float time = mod(czm_frameNumber,36000.) * .008;
    vec2 uv = p.xy*vec2(.12,.59);
    float chop = noise2(uv+time)+.55*noise2(uv*2.13-time)-.77;
    vec3 refl = reflect(ray,normalize(vec3(chop*.074,chop*.159,1.)));
    float fr = pow(max(0.,1.-abs(ray.z)),3.);
    vec3 water = mix(vec3(.035,.31,.345),vec3(.027,.087,.166),lowLight);
    water *= .82+.25*noise2(p.xy*.018)+.15*chop;
    vec3 color = mix(water,horizon(refl)*.84,fr*.88);
    float glint = max(dot(refl, sun()),0.);
    color += vec3(1.,.76,.42)*(pow(glint,270.)*1.6+pow(glint,23.)*.18)*(1.-lowLight);
    float streak = hash21(vec2(floor(p.x*.21+chop*3.),17.));
    float bank = abs(p.y+571.-65.*sin(p.x/520.));
    float glow = smoothstep(.62,1.,streak)*smoothstep(10.,80.,bank);
    if(p.x > -1650.) {
        color += vec3(1.,.42,.14)*glow*lowLight*.43;
        float deck = abs(p.x+135.-chop*18.);
        color += vec3(.8,.085,.02)*exp(-deck*.041)*(.42+chop*.4)*lowLight;
    }
    return color;
}

void main() {
    vec3 p = v_local.xyz;
    float kind = floor(v_local.w+.5);
    vec3 n = normalize(czm_inverseNormal * v_normalEC);
    vec3 ray = normalize(czm_inverseNormal * v_positionEC);
    float distanceM = length(v_positionEC);
    vec3 c = v_color.rgb;
    float night = smoothstep(.24,1.,u_twilight);
    float lowLight = mix(night,u_twilight,.52);
    if (kind == 10.) {
        out_FragColor = vec4(sky(ray),1.);
        return;
    }
    float diffuse = max(dot(n,sun()),0.);
    vec3 light = vec3(.53,.61,.72)+vec3(.76,.64,.51)*diffuse;
    light *= mix(vec3(1.),vec3(.145,.23,.38),lowLight);
    if (kind == 4.) {
        c = waves(p,ray,lowLight);
    } else if (kind > 0. && kind < 4. && abs(n.z)<.24) {
        c = facade(p,n,ray,c,kind,lowLight);
    } else if (kind == 9.) {
        c *= .78 + lowLight*.57;
        if (abs(p.y+374.)<6. && p.z>4. && p.z<8. && abs(n.z)<.99) {
            c *= .93+.18*sin(p.z*38.);
            c += vec3(.15,.12,.045)*max(0.,dot(n,-ray));
        }
    } else {
        if (kind == 5.) {
            float field = fbm(p.xy*.014) + .34*noise2(p.xy*.31);
            vec3 greens = mix(vec3(.065,.19,.16),vec3(.51,.61,.29),smoothstep(.17,1.12,field));
            c = mix(greens,vec3(.39,.38,.33),smoothstep(.19,.7,1.-n.z));
        } else if (kind == 6.) {
            c *= .74+.35*noise2(p.xy*.57)+.12*hash21(floor(p.xy*2.5));
        } else if (kind == 7.) {
            c *= .78+.22*noise2(p.xy*1.9);
            vec2 roads = fract(p.xy/vec2(30.,30.));
            c += vec3(.15,.09,.035)*lowLight*max(0.,1.-length(roads-.5)*2.4);
        } else if(kind == 8. || (kind > 0. && kind < 4.)) {
            c *= .85+.13*noise2(p.xy*.21)+.08*hash21(floor(p.xy/3.));
        }
        c *= light;
    }
    // Warm pools of light on the road and wet paving; these are not sensor returns.
    if (kind == 7.) {
        float t = min(abs(fract(p.x/36.)-.5),abs(fract(p.y/36.)-.5));
        c += vec3(.83,.36,.10)*exp(-t*7.)*lowLight*.42;
    }
    if (p.x > -104. && p.x < 155. && abs(p.y+374.) < 15. && p.z < 18.) {
        float side = abs(p.y+374.);
        float falloff = exp(-abs(p.z-4.)*.2-abs(side-5.)*.17);
        c += vec3(1.,.35,.095)*lowLight*falloff*.65;
        if (kind == 7.) {
            float shimmer = noise2(p.xy*vec2(10.,2.3));
            float puddle = smoothstep(.23,.77,fbm(p.xy*.5));
            float trail = pow(abs(cos(p.y*1.9+shimmer+noise2(p.xy*.45)*2.)),7.);
            c += mix(vec3(.92,.13,.035),vec3(1.,.73,.25),shimmer)*
                 lowLight*(.025+trail*.66)*shimmer*puddle;
            c *= .88+.12*smoothstep(.015,.05,min(fract(p.x*1.5),fract(p.y*1.5)));
        }
    }
    float haze = 1.-exp(-pow(distanceM/5000.,1.55));
    vec3 air = mix(horizon(ray),vec3(.46,.53,.68),.45*smoothstep(0.,.5,u_twilight)) * mix(.99,.53,night);
    if(kind == 5. && p.z > 50.) {
       float ridges = smoothstep(1300.,5600.,distanceM);
       c = mix(c,lightPalette(vec3(.28,.43,.54),vec3(.28,.255,.39),vec3(.10,.12,.24)),ridges*.78);
    }
    c = mix(c,air,haze);
    out_FragColor = vec4(c,1.);
}
