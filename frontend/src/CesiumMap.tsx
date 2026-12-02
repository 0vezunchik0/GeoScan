import { useEffect, useRef } from "react";
import * as Cesium from "cesium";
import type { Dataset } from "./types";

interface CesiumMapProps {
  dataset: Dataset | null;
  style: "natural" | "thermal";
  onEngineReady: (ready: boolean) => void;
  onError: (message: string) => void;
}

function rectangleFor(dataset: Dataset): Cesium.Rectangle | null {
  const bounds = dataset.bounds;
  return bounds ? Cesium.Rectangle.fromDegrees(bounds[0], bounds[1], bounds[2], bounds[3]) : null;
}

export function CesiumMap({ dataset, style, onEngineReady, onError }: CesiumMapProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<Cesium.Viewer | null>(null);
  const imageryRef = useRef<Cesium.ImageryLayer | null>(null);
  const tilesetRef = useRef<Cesium.Cesium3DTileset | null>(null);

  useEffect(() => {
    if (!containerRef.current) return;
    let viewer: Cesium.Viewer;
    try {
      viewer = new Cesium.Viewer(containerRef.current, {
        animation: false,
        timeline: false,
        baseLayerPicker: false,
        geocoder: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        fullscreenButton: false,
        infoBox: false,
        selectionIndicator: false,
        navigationInstructionsInitiallyVisible: false,
        baseLayer: false,
        terrainProvider: new Cesium.EllipsoidTerrainProvider(),
      });
      viewer.scene.backgroundColor = Cesium.Color.fromCssColorString("#07111f");
      viewer.scene.globe.show = true;
      viewer.scene.globe.baseColor = Cesium.Color.fromCssColorString("#122a43");
      viewer.scene.globe.depthTestAgainstTerrain = false;
      viewer.scene.skyBox = undefined;
      viewer.scene.skyAtmosphere = undefined;
      // Render a local grid immediately. It gives the user a visible map even
      // while the Natural Earth tiles are being fetched, and it also keeps the
      // viewer useful in an offline Docker environment.
      viewer.imageryLayers.addImageryProvider(new Cesium.GridImageryProvider({
        cells: 16,
        color: Cesium.Color.fromCssColorString("#83b9d8").withAlpha(0.16),
        glowColor: Cesium.Color.fromCssColorString("#73d6c6").withAlpha(0.02),
        glowWidth: 2,
        backgroundColor: Cesium.Color.TRANSPARENT,
      }));
      viewer.camera.setView({
        destination: Cesium.Cartesian3.fromDegrees(30, 52, 18_000_000),
        orientation: { heading: 0, pitch: Cesium.Math.toRadians(-90), roll: 0 },
      });
      viewerRef.current = viewer;
      onEngineReady(true);
      void Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII")).then((provider) => {
        if (!viewer.isDestroyed()) {
          viewer.imageryLayers.addImageryProvider(provider);
        }
      }).catch((cause) => onError(`Не удалось загрузить базовую карту: ${cause instanceof Error ? cause.message : String(cause)}`));
    } catch (error) {
      onEngineReady(false);
      onError(`Cesium не запустился: ${error instanceof Error ? error.message : String(error)}`);
      return;
    }

    return () => {
      imageryRef.current = null;
      tilesetRef.current = null;
      viewerRef.current = null;
      viewer.destroy();
    };
  }, [onEngineReady, onError]);

  useEffect(() => {
    const viewer = viewerRef.current;
    if (!viewer || !dataset) return;
    let disposed = false;
    if (imageryRef.current) {
      viewer.imageryLayers.remove(imageryRef.current, true);
      imageryRef.current = null;
    }
    if (tilesetRef.current) {
      viewer.scene.primitives.remove(tilesetRef.current);
      tilesetRef.current = null;
    }

    const rectangle = rectangleFor(dataset);
    if (!rectangle) {
      onError(dataset.message || "Для набора нет корректных WGS84-границ");
      return;
    }
    const styleUrl = `/data/${encodeURIComponent(dataset.id)}/style/thermal.png`;
    const pyramidUrl = style === "thermal"
      ? dataset.thermalImageryUrl || dataset.imageryUrl
      : dataset.imageryUrl;
    const singleImageUrl = pyramidUrl
      ? null
      : style === "thermal"
        ? styleUrl
        : dataset.previewUrl;
    try {
      // Keep a 2D raster visible for DEMs as well. The 3D mesh is an optional
      // enhancement and should never leave the map blank when it is absent or
      // still loading.
      if (singleImageUrl) {
        void Cesium.SingleTileImageryProvider.fromUrl(singleImageUrl, { rectangle }).then((provider) => {
          if (!disposed && !viewer.isDestroyed()) {
            const layer = viewer.imageryLayers.addImageryProvider(provider);
            layer.alpha = 0.94;
            imageryRef.current = layer;
          }
        }).catch((cause) => {
          if (!disposed) onError(`Не удалось подключить изображение: ${cause instanceof Error ? cause.message : String(cause)}`);
        });
      } else if (pyramidUrl) {
        // The generated pyramid has one tile at level 0 and 2^level tiles
        // on each axis. A local geographic tiling scheme matches that layout.
        // Levels beyond the pre-built preview pyramid are generated from the
        // source raster on demand, so zooming in keeps native detail.
        const tilingScheme = new Cesium.GeographicTilingScheme({
          rectangle,
          numberOfLevelZeroTilesX: 1,
          numberOfLevelZeroTilesY: 1,
        });
        const provider = new Cesium.UrlTemplateImageryProvider({
          url: pyramidUrl,
          rectangle,
          tilingScheme,
          maximumLevel: dataset.imageryMaxLevel ?? 3,
          tileWidth: 256,
          tileHeight: 256,
        });
        const layer = viewer.imageryLayers.addImageryProvider(provider);
        layer.alpha = 0.94;
        imageryRef.current = layer;
      }
    } catch (error) {
      onError(`Не удалось подключить изображение: ${error instanceof Error ? error.message : String(error)}`);
    }

    if (dataset.tilesetUrl) {
      void Cesium.Cesium3DTileset.fromUrl(dataset.tilesetUrl).then((tileset) => {
        if (disposed || viewer.isDestroyed()) {
          tileset.destroy();
          return;
        }
        tileset.maximumScreenSpaceError = 4;
        viewer.scene.primitives.add(tileset);
        tilesetRef.current = tileset;
      }).catch((cause) => {
        if (!disposed) onError(`Не удалось загрузить рельеф: ${cause instanceof Error ? cause.message : String(cause)}`);
      });
    }
    const centerLongitude = (dataset.bounds![0] + dataset.bounds![2]) / 2;
    const centerLatitude = (dataset.bounds![1] + dataset.bounds![3]) / 2;
    const latitudeMeters = Math.abs(dataset.bounds![3] - dataset.bounds![1]) * 111_000;
    const longitudeMeters = Math.abs(dataset.bounds![2] - dataset.bounds![0]) * 111_000 * Math.cos(Cesium.Math.toRadians(centerLatitude));
    const cameraHeight = Math.max(1_000, Math.max(latitudeMeters, longitudeMeters) * 2.5);
    // Orienting the camera toward the rectangle centre avoids the sideways
    // offset that a destination + pitch pair introduces.
    const pitch = Cesium.Math.toRadians(dataset.tilesetUrl ? -62 : -78);
    const center = Cesium.Cartesian3.fromDegrees(centerLongitude, centerLatitude);
    const radius = Math.max(50, Math.max(latitudeMeters, longitudeMeters) / 2);
    const range = cameraHeight / Math.sin(Math.abs(pitch));
    viewer.camera.flyToBoundingSphere(new Cesium.BoundingSphere(center, radius), {
      offset: new Cesium.HeadingPitchRange(0, pitch, range),
      duration: 0.8,
    });
    return () => {
      disposed = true;
    };
  }, [dataset, onError, style]);

  return <div ref={containerRef} className="cesium-map" aria-label="3D карта GeoTIFF" />;
}
