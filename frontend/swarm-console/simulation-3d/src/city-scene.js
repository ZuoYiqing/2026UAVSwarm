import {
  BoundingSphere,
  Cartesian3,
  DistanceDisplayCondition,
  Matrix4,
  Cartesian2,
  Color,
  ColorGeometryInstanceAttribute,
  ComponentDatatype,
  Geometry,
  GeometryAttribute,
  GeometryInstance,
  LabelStyle,
  NearFarScalar,
  PerInstanceColorAppearance,
  Primitive,
  PrimitiveType,
  ShadowMode,
} from "cesium";
import { buildCityGeometry } from "./city-geometry.js";
import { CITY_VIEWS, terrainHeight } from "./city-layout.js";

import { paint, surfaceId } from "./city-materials.js";
import fragmentShaderSource from "./city.frag.glsl?raw";
import { marketSigns } from "./waterfront.js";

const vertexShaderSource = `
in vec3 position3DHigh;
in vec3 position3DLow;
in vec3 normal;
in vec4 color;
in vec4 cityPoint;
in float batchId;
out vec3 v_positionEC;
out vec3 v_normalEC;
out vec4 v_color;
out vec4 v_local;
void main() {
    vec4 p = czm_computePosition();
    v_positionEC = (czm_modelViewRelativeToEye * p).xyz;
    v_normalEC = czm_normal * normal;
    v_color = color;
    v_local = cityPoint;
    gl_Position = czm_modelViewProjectionRelativeToEye * p;
}`;

function makeSign(text, vertical, color) {
  const canvas = document.createElement("canvas");
  canvas.width = vertical ? 96 : 512;
  canvas.height = vertical ? 384 : 128;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#341720";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.lineWidth = 5;
  ctx.strokeStyle = ctx.fillStyle = ctx.shadowColor = color;
  ctx.shadowBlur = 10;
  ctx.strokeRect(5, 5, canvas.width-10, canvas.height-10);
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = "bold " + (vertical ? 68 : 88) + "px KaiTi, serif";
  if (vertical) [...text].forEach((ch,i) => ctx.fillText(ch,48,56+i*91));
  else ctx.fillText(text,256,69);
  return canvas;
}

export function createCityScene(viewer, modelMatrix, toWorld) {
  const { geometries, stats } = buildCityGeometry();
  const layers = new Map();
  const uniforms = { u_twilight: 0.5 };
  const scene = viewer.scene;
  const daylight = scene.light.direction;
  const west = Matrix4.multiplyByPointAsVector(modelMatrix, new Cartesian3(.76,-.64,-.55),new Cartesian3());
  Cartesian3.normalize(west,west);
  for (const batch of geometries) {
    const { geometry: mesh, color, layer } = batch;
    const positions = new Float64Array(mesh.attributes.position.array);
    // Keep metre-level texture coordinates independent of Cesium's split ECEF positions.
    const local = new Float32Array(4 * mesh.attributes.position.count);
    const material = surfaceId(color);
    for (let i = 0, j = 0; i < positions.length; i += 3, j += 4) {
      local[j] = positions[i];
      local[j+1] = positions[i+1];
      local[j+2] = positions[i+2];
      local[j+3] = material;
    }
    const geometry = new Geometry({
      attributes: {
        position: new GeometryAttribute({
          componentDatatype: ComponentDatatype.DOUBLE,
          componentsPerAttribute: 3,
          values: positions,
        }),
        cityPoint: new GeometryAttribute({
          componentDatatype: ComponentDatatype.FLOAT,
          componentsPerAttribute: 4,
          values: local,
        }),
        normal: new GeometryAttribute({
          componentDatatype: ComponentDatatype.FLOAT,
          componentsPerAttribute: 3,
          values: mesh.attributes.normal.array,
        }),
      },
      indices: mesh.index.array,
      primitiveType: PrimitiveType.TRIANGLES,
      boundingSphere: BoundingSphere.fromVertices(positions),
    });
    const key = color === paint.sky ? "sky" : layer;
    if (!layers.has(key)) layers.set(key, []);
    layers
      .get(key)
      .push(
        new GeometryInstance({
          geometry,
          attributes: {
            color: ColorGeometryInstanceAttribute.fromColor(
              Color.fromCssColorString(color),
            ),
          },
        }),
      );
    mesh.dispose();
  }
  const primitives = new Map();
  for (const [layer, geometryInstances] of layers) {
    const appearance = new PerInstanceColorAppearance({
      translucent: false, closed: true, vertexShaderSource, fragmentShaderSource,
    });
    appearance.uniforms = uniforms;
    primitives.set(
      layer,
      viewer.scene.primitives.add(
        new Primitive({
          geometryInstances,
          modelMatrix,
          appearance,
          compressVertices: false,
          asynchronous: false,
          allowPicking: false,
          shadows: layer === "sky" ? ShadowMode.DISABLED : ShadowMode.ENABLED,
        }),
      ),
    );
  }
  const signs = marketSigns.map(({ text, position, color, vertical }) =>
    viewer.entities.add({
      position: toWorld(position),
      billboard: {
        image: makeSign(text,vertical,color),
        width: vertical ? .92 : 8, height: vertical ? 3.68 : 2,
        sizeInMeters: true,
        distanceDisplayCondition: new DistanceDisplayCondition(0,150),
      },
    }),
  );
  const labels = [];
  for (const [id, text, position] of [
    ["campus", "无人系统测试园区", [0, 80, 35]],
    ["downtown", "中央商务区", [850, 630, 240]],
    ["river", "青岚河 / 滨河立交", [360, -540, 70]],
    ["hills", "西岭森林公园", [-1040, 850, terrainHeight(-1040, 850) + 45]],
    ["homes", "南岸生活区", [-250, -990, 75]],
  ])
    labels.push(
      viewer.entities.add({
        id: `city-label:${id}`,
        position: toWorld(position),
        label: {
          text,
          font: "500 14px Microsoft YaHei",
          fillColor: Color.WHITE,
          outlineColor: Color.fromCssColorString("#24392f"),
          outlineWidth: 4,
          style: LabelStyle.FILL_AND_OUTLINE,
          scaleByDistance: new NearFarScalar(300, 1, 6000, 0.65),
          pixelOffset: new Cartesian2(0, -10),
          disableDepthTestDistance: Number.POSITIVE_INFINITY,
        },
      }),
    );
  let visible = true;
  const enabled = new Set(primitives.keys());
  const sync = () => {
    primitives.forEach((primitive, key) => {
      primitive.show = visible && enabled.has(key);
    });
    signs.forEach((e) => { e.show = visible && enabled.has("buildings"); });
    labels.forEach((entity) => {
      entity.show = visible && enabled.has("labels");
    });
    viewer.scene.requestRender();
  };
  return {
    stats,
    views: CITY_VIEWS,
    setTwilight(value) {
      uniforms.u_twilight = value;
      scene.requestRender();
    },
    setVisible(value) {
      visible = value;
      scene.globe.show = !value;
      scene.light.direction = value ? west : daylight;
      viewer.shadowMap.darkness = value ? .78 : .3;
      viewer.shadowMap.enabled = value && document.querySelector("#shadows-toggle").checked;
      viewer.shadowMap.softShadows = value;
      scene.screenSpaceCameraController.minimumZoomDistance = value ? 2 : 35;
      sync();
    },
    setLayer(key, value) {
      if (value) enabled.add(key);
      else enabled.delete(key);
      sync();
    },
    destroy() {
      primitives.forEach((p) => viewer.scene.primitives.remove(p));
      [...labels, ...signs].forEach((e) => viewer.entities.remove(e));
    },
  };
}
