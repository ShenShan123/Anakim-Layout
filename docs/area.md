# Routed block area

All 120 blocks shrank at the same released design IDs. Their combined bounding-box area fell from **434,248.1 to 256,202.9 µm²**, a **41.0%** reduction. The median block shrank by 42.4%. Individual reductions ranged from 23.1% for GF180MCU `gm_c_third_order` to 59.5% for SKY130 `pmos_input`.

[Per-topology areas](areas.csv) · [Layout index and design IDs](../layouts/index.csv) · [Verification results](../layouts/summary.json)

## Results by class

Each area is the sum of the routed GDS bounding boxes in µm² for one process. Percentages use unrounded areas.

| Class | Topologies | SKY130 before | SKY130 after | Saved | GF180MCU before | GF180MCU after | Saved |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| adc | 3 | 7,921.3 | 4,471.0 | 43.6% | 11,700.5 | 6,624.9 | 43.4% |
| bandgap | 6 | 19,685.0 | 13,533.0 | 31.3% | 33,390.1 | 20,504.2 | 38.6% |
| buck | 6 | 8,176.2 | 5,025.4 | 38.5% | 11,331.1 | 6,632.4 | 41.5% |
| comparator | 3 | 19,258.8 | 9,042.7 | 53.0% | 21,891.2 | 10,555.3 | 51.8% |
| converter | 3 | 44,594.1 | 28,034.0 | 37.1% | 51,506.0 | 29,866.3 | 42.0% |
| dac | 3 | 6,746.6 | 3,835.1 | 43.2% | 8,286.8 | 4,665.0 | 43.7% |
| delay | 3 | 3,787.4 | 2,289.0 | 39.6% | 4,998.9 | 2,920.8 | 41.6% |
| differential | 3 | 5,861.9 | 2,958.6 | 49.5% | 8,099.1 | 3,876.8 | 52.1% |
| filter | 3 | 24,746.8 | 17,297.2 | 30.1% | 39,781.1 | 28,842.8 | 27.5% |
| ldo | 6 | 14,791.2 | 7,167.4 | 51.5% | 28,398.1 | 14,770.9 | 48.0% |
| mux | 3 | 7,119.8 | 3,564.3 | 49.9% | 17,015.1 | 9,177.8 | 46.1% |
| opamp | 6 | 5,086.2 | 3,005.3 | 40.9% | 11,474.0 | 6,692.4 | 41.7% |
| ota | 6 | 4,161.3 | 2,556.6 | 38.6% | 4,268.9 | 2,395.9 | 43.9% |
| sampler | 3 | 1,365.7 | 773.0 | 43.4% | 2,813.0 | 1,814.4 | 35.5% |
| sensor | 3 | 2,524.0 | 1,431.8 | 43.3% | 3,467.9 | 1,878.7 | 45.8% |
| **Total** | **60** | **175,826.3** | **104,984.5** | **40.3%** | **258,421.8** | **151,218.4** | **41.5%** |

## Measurement and scope

The baseline is the saved sweep at commit `6f5114f`. For each topology and process, the comparison uses the top cell's full hierarchical bounding box, including routing, taps and wells. Width and height are rounded to integer nanometres before multiplication. Adding the areas measures the change across the dataset. The blocks are separate layouts.

The release IDs, sizes, instance counts, port names, exclusions and flattened reference netlists were unchanged. After translating each transistor cell to its diffusion origin, the diffusion and extracted gate polygons matched the baseline. The intentional mask changes include shorter gate leads, tighter guard rings, different passive folds and arrays, and new interconnect. Some blocks trade width for height or move pins to the opposite edge.

KLayout checked the new GDS files against the same DRC and LVS decks and process models. The [physical circuit boundaries](scope.md) still apply. These measurements do not establish post-layout electrical performance.
