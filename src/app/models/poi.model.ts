export interface POI {
  id: string;
  name: string;
  latitude: number;
  longitude: number;
  elevation?: number;
  towerHeight?: number;
  marker?: L.Marker;
  dbId?: number;  // Database ID for backend persistence
}

export interface ElevationPoint {
  distance: number;
  elevation: number;   // surface height used for line of sight (ground + buildings/trees)
  lat: number;
  lon: number;
  ground?: number;     // bare ground height, when the terrain data has it (GEM-15)
  obstacle?: number;   // buildings or trees above the ground, in metres
}

export interface Connection {
  id: string;
  fromPOI: POI;
  toPOI: POI;
  distance: number;
  signalStrength: number;
  elevationProfile?: ElevationPoint[];
  lineOfSight?: boolean;
  minClearance?: number;
  terrainSource?: string;
  terrainAttribution?: string;  // credit line the data licence asks for  // e.g. "Copernicus GLO-30, 30 m"
  polyline?: L.Polyline;
  dbId?: number;  // Database ID for backend persistence
}

export interface LOSAnalysis {
  isClear: boolean;
  minClearance: number;
  signalStrength: number;
  recommendation: string;
  status: 'excellent' | 'good' | 'fair' | 'poor' | 'blocked';
}

export interface AnalysisStats {
  totalPoints: number;
  totalConnections: number;
  maxDistance: number;
  averageDistance: number;
  strongestConnection: Connection | null;
  elevationRange?: { min: number; max: number };
}

export interface RadioDevice {
  id: string;
  name: string;
  type: 'wifi' | 'cellular' | 'radio' | 'microwave';
  frequency: string; // e.g., "2.4 GHz", "5 GHz", "900 MHz"
  maxRange: number; // in kilometers
  minSignalStrength: number; // minimum required signal strength
  optimalRange: number; // optimal range in kilometers
  powerOutput: string; // e.g., "20 dBm", "100 mW"
  sensitivity: string; // e.g., "-95 dBm"
  description: string;
}

export interface DeviceRecommendation {
  device: RadioDevice;
  suitability: 'excellent' | 'good' | 'marginal' | 'unsuitable';
  reason: string;
  estimatedPerformance: string;
}
