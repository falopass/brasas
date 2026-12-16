# MAPA-186 · Cicatrices históricas y severidad de quema del (CR)2 (1984–2018)

Verificado en vivo el **16 de diciembre de 2026** contra el DOI
<https://doi.org/10.1594/PANGAEA.941127> y la página de PANGAEA del conjunto.
Este documento fija el metadato, el esquema real, las unidades y la decisión de
almacenamiento. El pipeline vive en `scripts/local/build_cicatrices_cr2.py` y las
pruebas en `tests/test_cicatrices_cr2.py`.

## 1. Metadato verificado

| Campo | Valor verificado |
|---|---|
| Título del conjunto | *Fire Scars: remotely sensed historical burned area and fire severity in Chile between 1984-2018* |
| Autores | Miranda, A.; Mentler, R.; Moletto Lobos, I.; Alfaro, G.; Aliaga, L.; Balbontín, D.; Barraza, M.; Baumbach, S.; Calderón, P.; Cardenas, F.; Castillo, I.; Gonzalo, C.; de la Barra, F.; Galleguillos, M.; Gonzalez, M.; Hormazabal, C.; Lara, A.; Mancilla, I.; Muñoz, F.; Oyarce, C.; Pantoja, F.; Ramirez, R.; Urrutia, V. |
| Año | 2022 |
| Publicación | PANGAEA, 15-feb-2022; DOI registrado el 8-ago-2022 |
| DOI | `10.1594/PANGAEA.941127` |
| Licencia | **CC BY 4.0** (`Creative Commons Attribution 4.0 International`), literal en el metadato |
| Artículo asociado | Miranda et al. (2022), *The Landscape Fire Scars Database: mapping historical burned area and fire severity in Chile*, Earth Syst. Sci. Data 14, 3599–3613, <https://doi.org/10.5194/essd-14-3599-2022> |
| Cobertura | 8.153 cicatrices reconstruidas de 12.250 incendios ≥ 10 ha registrados por CONAF; temporadas 1985–2018 |
| Resolución | ~30 m (Landsat 5/7/8) |
| CRS | **EPSG:4326** en todos los productos (declarado en `File_Description.txt`) |
| Descarga | 16 objetos: `File_Description.txt`, 14 ZIP regionales (1,2–14,2 GB; ~114 GB en total) y `FireScar_CL_Summary_1985-2018.xlsx` (2,3 MB) |

Cita literal de PANGAEA:

> Miranda, A.; Mentler, R.; Moletto Lobos, I.; Alfaro, G.; Aliaga, L.; Balbontín, D.; Barraza, M.; Baumbach, S.; Calderón, P.; Cardenas, F.; Castillo, I.; Gonzalo, C.; de la Barra, F.; Galleguillos, M.; Gonzalez, M.; Hormazabal, C.; Lara, A.; Mancilla, I.; Muñoz, F.; Oyarce, C.; Pantoja, F.; Ramirez, R.; Urrutia, V. (2022): Fire Scars: remotely sensed historical burned area and fire severity in Chile between 1984-2018 [dataset]. PANGAEA, <https://doi.org/10.1594/PANGAEA.941127>

La página advierte que la descarga del ZIP/TAR completo pide cuenta de usuario;
la planilla resumen se descarga sin cuenta. Huellas de la planilla usada:

- MD5: `491cee0f10c97e8ec998df9ba26d7e95` (coincide con el publicado por PANGAEA).
- SHA-256: `05ef27ede080e6829770e4c7d2f9921a46bffeff50685244229ea1e54ef6fc1e`.
- Tamaño: 2.379.123 bytes.

## 2. Esquema real

### 2.1 Planilla resumen (`Fire_Summary`, 12.250 filas + encabezado)

Columnas verificadas, en orden:

1. `FireID` — identificador del incendio (texto, por ejemplo `ID100000`).
2. `FireSeason` — temporada julio–junio (numérica; 2016 = julio 2015 a junio 2016).
3. `RegionCode` — código ISO 3166-2:CL (`CL-ML`, `CL-BI`, …).
4. `Region_CONAF` — nombre de la región según CONAF.
5. `FireName_CONAF` — nombre del incendio según CONAF.
6. `Area_CONAF [ha]` — superficie oficial informada por CONAF, **en hectáreas**.
7. `IgnitionDate_CONAF` — fecha de inicio (texto `AAAA-MM-DD`).
8. `ControlDate_CONAF` — fecha de control (texto `AAAA-MM-DD`).
9. `Latitude [°]` — latitud del punto de inicio (grados decimales, EPSG:4326).
10. `Longitude [°]` — longitud del punto de inicio (grados decimales, EPSG:4326).
11. `FireScar` — 1 si se reconstruyó la cicatriz; 0 si no.
12. `FolderLocation` — carpeta de los productos.
13. `FireScarImgName` — ráster de la cicatriz (`FireScar_*.tif`).
14. `PreFireImgName` — mosaico previo (`ImgPreF_*.tif`).
15. `PostFireImgName` — mosaico posterior (`ImgPosF_*.tif`).
16. `RdNBRImgName` — ráster RdNBR (`RdNBR_*.tif`).
17. `SeverityImgName` — ráster de severidad (`Severity_*.tif`).
18. `FireScarVectorName` — vector de la cicatriz (`FireScar_*.shp`).
19. `SeverityVectorName` — vector de severidad (`Severity_*.shp`).
20. `Threshold` — valor de RdNBR usado para separar quemado de no quemado.
21. `NorthBoundLatitude [°]` — borde norte de la envolvente.
22. `SouthBoundLatitude [°]` — borde sur de la envolvente.
23. `WestBoundLongitude [°]` — borde oeste de la envolvente.
24. `EastBoundLongitude [°]` — borde este de la envolvente.
25. `Width [pixels]` — ancho del ráster.
26. `Height [pixels]` — alto del ráster.
27. `TotalArea [m2]` — superficie de la cicatriz, **en metros cuadrados**.
28. `AreaUnchS [m2]` — superficie de severidad «sin cambio», **en m²**.
29. `AreaLowS [m2]` — superficie de severidad baja, **en m²**.
30. `AreaModS [m2]` — superficie de severidad moderada, **en m²**.
31. `AreaHighS [m2]` — superficie de severidad alta, **en m²**.
32. `FireScarPolygons` — número de polígonos del vector de cicatriz.
33. `SeverityPolygons` — número de polígonos del vector de severidad.
34. `OverlapIDs` — identificadores de cicatrices que se superponen.
35. `Observations` — observaciones puntuales (por ejemplo, cambios de límite regional).

### 2.2 Vectores `FireScar_*.shp` y `Severity_*.shp`

Todos en EPSG:4326, sin reproyección necesaria. `FireScar` trae los polígonos
de la cicatriz y `Severity` los polígonos por clase. Campos del vector de
cicatriz:

- `FireID`, `Region`, `Season`, `FireName`, `IgnDate`, `CtrlDate`, `IgnLat`, `IgnLon`.
- `NDVIMean`, `PolygArea` (m²), `NIRMin`.
- `TotalArea` (m²), `AreaUnchS`, `AreaLowS`, `AreaModS`, `AreaHighS` (m²).
- `AreaCONAF` (**hectáreas**), `OverlapIDs`.

El vector de severidad repite los metadatos y agrega `Severity` con
`0 = sin cambio`, `1 = baja`, `2 = moderada`, `3 = alta`. Los cortes de RdNBR
son los de Miller y Thode (2007): sin cambio `< 69`, baja `69–315`, moderada
`316–640`, alta `≥ 641`.

### 2.3 Unidades, fechas y zona horaria

- `TotalArea` y `Area*S` están en **m²**; se dividen por 10.000 para publicar
  hectáreas (1 ha = 10.000 m²). El test fija la conversión.
- `Area_CONAF` ya viene en **hectáreas**; no se multiplica ni se divide.
- Las fechas son de calendario de Chile, **sin hora**. No se convierten a UTC:
  convertirlas con un offset fijo las haría saltar de día. `temporada` se
  calcula con el corte julio–junio.
- La temporada 1985 empieza en julio de 1984; por eso el título del conjunto
  dice 1984–2018 aunque la tabla cubra temporadas 1985–2018.

## 3. Lo que dicen los datos (corrida real del 16-dic-2026)

Corrida con `--entrada FireScar_CL_Summary_1985-2018.xlsx --resumen ... --puntos ...`
y fecha fija `2026-12-16T00:00:00Z`:

- 12.250 incendios en la tabla; **8.153 cicatrices** (66,56 %) y 4.097 sin
  cicatriz reconstruida.
- Superficie de cicatriz: **2.489.846,8 ha** (24.898.467.680 m²).
- Superficie CONAF declarada para esas 8.153 cicatrices: **1.610.677,0 ha**.
  No es la suma de los 12.250 incendios: los 4.097 sin cicatriz también
  declaran `Area_CONAF`, pero quedan fuera de las superficies publicadas.
- Severidad: sin cambio **0,0 ha**; baja **19.479,0 ha**; moderada
  **657.309,1 ha**; alta **1.813.061,9 ha**. La suma (2.489.850,0 ha) difiere
  del total en 3,2 ha por redondeo de la propia planilla (0,0001 %).
- Temporadas 1985–2018 (34 temporadas), 9 códigos regionales.
- Chequeos del pipeline: conteo 8.153 + 4.097 = 12.250; severidad dentro de
  0,1 % del área; temporadas en rango. Todos en verde.

Por década:

| Década | Temporadas | Cicatrices | Área cicatriz (ha) | Área CONAF (ha) |
|---|---|---:|---:|---:|
| 1980s | 1985–1989 | 603 | 103.510,4 | 96.520,0 |
| 1990s | 1990–1999 | 1.198 | 412.702,6 | 209.704,7 |
| 2000s | 2000–2009 | 2.792 | 482.451,4 | 307.871,8 |
| 2010s | 2010–2018 | 3.560 | 1.491.182,3 | 996.580,5 |

Por región:

| Código | Región | Cicatrices | Área cicatriz (ha) | Área CONAF (ha) | Temporadas |
|---|---|---:|---:|---:|---|
| CL-AR | La Araucanía | 1.360 | 191.412,7 | 154.226,6 | 1986–2018 |
| CL-BI | Biobío | 1.886 | 697.686,7 | 378.705,5 | 1985–2018 |
| CL-CO | Coquimbo | 145 | 12.101,1 | 19.820,6 | 1988–2018 |
| CL-LI | O'Higgins | 1.039 | 430.106,8 | 300.787,2 | 1986–2018 |
| CL-LL | Los Lagos | 281 | 28.532,5 | 39.556,1 | 1986–2018 |
| CL-LR | Los Ríos | 122 | 5.243,4 | 6.612,9 | 1986–2018 |
| CL-ML | Maule | 935 | 733.644,4 | 378.125,3 | 1986–2018 |
| CL-RM | Metropolitana de Santiago | 951 | 194.944,5 | 152.107,7 | 1986–2018 |
| CL-VS | Valparaíso | 1.434 | 196.174,8 | 180.735,0 | 1986–2018 |

Lecturas importantes:

1. **`TotalArea` no es `Area_CONAF`.** La diferencia global es +54,6 %, pero no
   tiene signo único: Coquimbo y Los Lagos tienen más área CONAF que cicatriz.
   No se puede usar una como la otra ni corregir una con la otra.
2. **La clase «unchanged» suma cero** en la planilla: la máscara de la cicatriz
   solo cubre píxeles quemados. No es que no exista vegetación sin cambio; no
   se vectorizó como clase en esta tabla.
3. **La cobertura crece con el tiempo.** El artículo reporta 35 % de incendios
   reconstruidos en 1985–1994, 63 % en 1995–2004, 82 % en 2005–2014 y 93 % en
   2015–2018. Una serie por década no es comparable sin declarar esa cobertura.
4. **Hay cicatrices superpuestas.** `OverlapIDs` marca los casos; sumar
   superficies por región o década puede contar dos veces esos píxeles. El
   pipeline no elimina esos registros: los declara.
5. **Nueve códigos regionales, no diez.** La tabla usa la división previa a
   Ñuble; el artículo habla de diez regiones del área de estudio. `CL-NB` no
   aparece en la planilla.

## 4. Pipeline reproducible

```bash
# Resumen y puntos de inicio desde la planilla pública (descarga 2,3 MB, MD5 verificado)
python scripts/local/build_cicatrices_cr2.py --descargar \
    --resumen data/cache/cicatrices_cr2/resumen.json \
    --puntos data/cache/cicatrices_cr2/puntos-inicio.geojson

# Resumen + polígonos desde un GeoJSON/SHP de una región ya extraída
python scripts/local/build_cicatrices_cr2.py \
    --entrada FireScar_CL_Summary_1985-2018.xlsx \
    --vectores FireScar_CL-ML_Maule.geojson \
    --resumen /tmp/resumen.json \
    --geojson /tmp/cicatrices-cr2.geojson
```

Qué hace el script:

- Lee la planilla `.xlsx` con la biblioteca estándar (ZIP + XML), sin
  `openpyxl` ni dependencias nuevas; también acepta CSV.
- Acepta GeoJSON; para `.shp` usa `geopandas`/`pyogrio` de
  `requirements-geo.txt` y falla con un mensaje claro si no están instalados.
- Los ZIP de vectores extraen también `.shx`, `.dbf`, `.prj`, `.cpg`, `.sbn`,
  `.sbx`, `.qix` y `.shp.xml` del mismo nombre base; sin esos compañeros
  GeoPandas no puede leer el `.shp`.
- Registra en `source.input_files` la huella del `.shp` y la de sus compañeros
  `.dbf`, `.prj`, `.cpg`, `.shx` y `.shp.xml`, porque también determinan las
  superficies leídas.
- `--vectores` alimenta el resumen aunque no se pida `--geojson`; `--geojson`
  solo controla la salida de polígonos.
- Excluye de la entrada las rutas de salida (`--resumen`, `--puntos`,
  `--geojson`), para poder regenerar el resumen dentro de la misma carpeta sin
  releerlo como GeoJSON.
- Rechaza que una salida coincida con una entrada explícita, para no
  sobrescribir un vector de origen.
- Al recorrer carpetas, ignora los GeoJSON de puntos generados por el propio
  pipeline (`metadata.kind = ignition_points`), para no contarlos como
  geometrías de cicatriz.
- Normaliza `FireID`, temporada, región, fechas, coordenadas, área de cicatriz
  y severidad. Descarta filas sin identificador, sin coordenadas, fuera de
  Chile, con temporada fuera de 1984–2019 o sin área; cuenta cada motivo.
- Deduplica por `FireID` y conserva la fila con cicatriz y mayor área.
- Une los polígonos del mismo `FireID` y simplifica en metros locales
  (`lon * cos(lat) * 111.320`, `lat * 111.320`) con Douglas–Peucker y tope de
  vértices; conserva huecos y multipolígonos. Repara colecciones que mezclan
  polígono y línea y multipolígonos que se tocan tras redondear. Si la
  simplificación o el redondeo se salen de 85–115 % del área, reintenta con
  más decimales y, si hace falta, vuelve a la geometría original. Redondea a
  4 decimales (~11 m), con hasta 8 si la cicatriz es estrecha, y orienta los
  anillos según RFC 7946.
- Escribe un resumen agregado (por década y región), un GeoJSON de puntos de
  inicio opcional y un GeoJSON de polígonos opcional. El resumen real pesa
  7,5 KB; los puntos reales, 2,77 MB; los polígonos dependen de cuántas
  regiones se procesen.
- Verifica el MD5 de la descarga antes de escribir y deja la huella SHA-256 en
  `source.input_files`.
- Guarda de tamaño: si el destino cae dentro de `web/data`, exige ≤ 2,5 MB por
  archivo y ≤ 4 MiB en el total de primer nivel, el mismo tope de
  `tests/test_data_files.py`. No escribe nada que rompa ese presupuesto.

Contrato del resumen (claves principales):

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-16T00:00:00Z",
  "source": {"citation": "...", "doi": "...", "license": "CC BY 4.0", "crs": "EPSG:4326", "input_files": []},
  "coverage": {"records_total": 12250, "scars": 8153, "without_scar": 4097, "seasons": {"min": 1985, "max": 2018}, "regions": ["CL-AR", "..."]},
  "totals": {"scars": 8153, "area_scar_ha": 2489846.8, "area_conaf_ha": 1610677.0, "severity_ha": {"unchanged": 0.0, "low": 19479.0, "moderate": 657309.1, "high": 1813061.9}},
  "decades": [], "regions": [], "quality": {}, "checks": [], "notes": []
}
```

Contrato del GeoJSON de polígonos: `FeatureCollection` con `metadata.kind =
"fire_scar_polygons"`, `id` = `FireID`, geometría `Polygon`/`MultiPolygon` en
EPSG:4326 con orden `[lon, lat]`, y propiedades `season`, `region_code`,
`region`, `name`, `ignition_date`, `control_date`, `area_scar_ha`,
`area_conaf_ha`, `severity_ha`, `polygons`, `severity_polygons` y
`overlap_ids`. No incluye el perímetro oficial de CONAF.

Contrato del GeoJSON de puntos: `metadata.kind = "ignition_points"`; cada
`Point` es el punto de inicio CONAF, **no** el centro ni el perímetro de la
cicatriz.

### Cómo procesar un ZIP regional

Los ZIP regionales piden cuenta de PANGAEA y pesan 1,2–14,2 GB. El script no
los descarga solo. Flujo recomendado:

1. Descargar el ZIP de la región desde el DOI y extraerlo.
2. Unir los `FireScar_*.shp` de la región en un GeoJSON. Con `ogr2ogr`:
   `ogr2ogr -f GeoJSON -t_srs EPSG:4326 maule.geojson FireScar_CL-ML_*.shp`
   (o abrir la carpeta en QGIS y exportar como GeoJSON).
3. Correr el script con `--vectores maule.geojson`.
4. Subir el GeoJSON resultante a R2 y servir la URL desde la capa cuando se
   active la interfaz.

El ZIP completo de una región se puede pasar al script, pero extraerlo y leer
miles de SHP es lento; por eso el script rechaza más de 25 SHP en un ZIP y pide
unirlos primero.

## 5. Decisión de almacenamiento

**No se versiona la geometría ni el resumen en `web/data`.** Medido el
16-dic-2026, los archivos de primer nivel de `web/data` suman 4.189.258 bytes:
quedan **5.046 bytes** bajo el tope de 4 MiB de `test_data_files.py`. El
resumen real pesa 7,5 KB y los puntos 2,77 MB; cualquiera de los dos rompería
el tope. La única incorporación a `web/data` es la fila de licencia (292 bytes),
que deja el total en 4.189.258 bytes.

Conclusión:

- El resumen y los GeoJSON se generan **fuera** de `web/data` (por ejemplo,
  `data/cache/cicatrices_cr2/`) y se publican en R2 si se decide activar la
  capa.
- No se toca `casos.js` ni `map.js` en esta entrega: el build servido está en
  ~124,8 KB bloqueantes y ~274,6 KB totales, con menos de 1 KB de holgura
  frente a los topes de 125/275 KB. Sumar código o datos al arranque rompería
  el presupuesto. La activación debe venir con una medición y, si hace falta,
  con un recorte de peso en otro lugar.
- El artefacto de R2 puede ser el GeoJSON completo o dividido por región
  (recomendado para no pedir 20–50 MB de una vez). El resumen de 7,1 KB sí
  podría servirse como JSON pequeño desde R2 o desde una ruta estática si se
  libera espacio en `web/data`.

## 6. Cómo cruzarlo con `casos.js` cuando se active

- El cruce primario es por `FireID` cuando el caso tenga el identificador; si
  no, por `region_code` + fecha de inicio ± 5 días + nombre normalizado
  (mayúsculas, sin tildes). El catálogo de casos usa `start_utc` y `bbox`; no
  se debe inventar un `FireID`.
- Mostrar la superficie de cicatriz como **«estudio»**, separada de la cifra
  oficial de CONAF. Nunca reemplazar `Area_CONAF` por `TotalArea` ni rotular la
  cicatriz como perímetro oficial.
- La tarjeta de recurrencia puede leer el resumen por región/década y decir,
  por ejemplo, «en la década de 2010 se reconstruyeron N cicatrices en esta
  región», con la cobertura de la base y la cita. No es un conteo de todos los
  incendios: solo los ≥ 10 ha que Landsat pudo reconstruir.
- Si se muestra la capa en el mapa, usar una subcapa opcional (no encendida
  por defecto), con la atribución «(CR)2 · Miranda et al. (2022) · CC BY 4.0»
  y un enlace al DOI. La opacidad y el orden deben dejar ver los focos en vivo.

## 7. Limitaciones y cuidados

- La cicatriz es una **estimación satelital**; el perímetro y la superficie
  oficiales son los de CONAF. No sirve para atribuir responsabilidad ni para
  calcular indemnizaciones.
- Solo entran incendios ≥ 10 ha; los incendios pequeños y las quemas
  agrícolas quedan fuera por diseño.
- La cobertura histórica es desigual (35 % en 1985–1994, 93 % en 2015–2018) y
  las regiones húmedas del sur tienen más nubes y menos escenas útiles.
- `OverlapIDs` puede duplicar superficie al agregar. El resumen lo declara y no
  corrige esos píxeles.
- La severidad es RdNBR, no una validación de campo. Los cortes de Miller y
  Thode (2007) son una referencia; no son una verdad local.
- No hay datos personales: solo identificadores de incendios, nombres de
  incendios, región, fechas, coordenadas de inicio y superficies.
- La base está cerrada en junio de 2018. Cualquier vista que la use debe decir
  «histórico», no «en vivo».

## 8. Revisión geoespacial (geo-reviewer)

| Punto | Resultado |
|---|---|
| Unidades ha vs m² | Pasa: `TotalArea`/`Area*S` se dividen por 10.000; `Area_CONAF` se conserva en ha; el test fija la conversión. |
| Orden lon/lat | Pasa: el GeoJSON se escribe como `[lon, lat]`; el test usa un punto en (-71, -35) y el pipeline rechaza un archivo con orden `[lat, lon]`. |
| CRS | Pasa: entrada y salida en EPSG:4326; la simplificación se hace en metros locales y vuelve a grados. |
| Zona horaria | Pasa: fechas de calendario de Chile sin hora; no se aplica offset fijo. |
| Frescura | Pasa: el metadato declara `published` 2022-02-15, cobertura hasta junio de 2018 y `generated_at` de la corrida; se rotula como histórico. |
| Deduplicación | Pasa: `FireID` es la clave; se agrupan polígonos del mismo incendio y se declaran los `OverlapIDs`. Los incendios distintos no se fusionan. |
| Límites de Chile | Pasa: se descartan coordenadas fuera de lon [-110, -66] y lat [-56, -17]. |
| Peso | Pasa: no se agrega nada a `web/data` salvo la licencia; los artefactos van a R2. |

No hay hallazgos bloqueantes de datos. La misma revisión dejó tres hallazgos
menores de robustez, ninguno reproducible con la planilla ni los vectores
oficiales: el marcador `severity_excede_area` no se expone en `quality`; un
vector sin `IgnLat`/`IgnLon` usa el centroide sin declararlo en la salida; y un
vector que activa una fila `FireScar=0` con `TotalArea=0` no rescata el área de
la geometría. Quedan anotados para un seguimiento, no bloquean esta entrega.
El punto que debe quedar visible en la interfaz es la diferencia entre
`TotalArea` (satélite) y `Area_CONAF` (oficial).

## 9. Evidencia de la corrida local

```text
Resumen: /tmp/cicatrices-cr2-resumen.json (7.5 KB)
Puntos: /tmp/cicatrices-cr2-puntos.geojson (2.77 MB, 8153 features)
Cicatrices: 8153 · 2489846.8 ha de cicatriz · 1610677.0 ha CONAF · temporadas 1985–2018 · 9 regiones
```

Chequeos del resumen real: `conteo`, `severidad` y `temporadas` en verde;
`resumen_oficial` también cuando el MD5 del archivo coincide con el publicado.
El CI no descarga PANGAEA: las pruebas usan fixtures sintéticos con el mismo
esquema y la corrida real se verificó localmente con la planilla oficial y su
MD5.
