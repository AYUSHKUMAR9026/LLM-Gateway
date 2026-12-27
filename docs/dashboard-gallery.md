# Dashboard gallery

The following screenshots show the mock-backed application with synthetic workspace and request data. Provider costs and savings in these demonstrations are notional. The screenshots were captured in an isolated Compose project at 1280 x 720 browser viewport with full-page captures for long views. Its API uses port 8002 and its dashboard uses 3102. Standard local startup uses ports 8001 and 3101. The scripted provider outputs illustrate execution and accounting even when the quality monitor rejects a response.

## Public website

![Public landing page](images/public-landing.png)

## Customer workspace

| View | Preview |
| --- | --- |
| Overview | ![Customer overview](images/customer-overview.png) |
| Provider connections | ![Provider connections](images/customer-providers.png) |
| Models and optimization | ![Models and optimization](images/customer-models.png) |
| Playground | ![Playground](images/customer-playground.png) |
| Exact cache hit | ![Exact cache hit with zero provider attempts and tokens](images/customer-exact-hit.png) |
| Experimental semantic hit | ![Verified arithmetic semantic cache hit with zero provider attempts](images/customer-semantic-hit.png) |
| Automatic routing | ![Automatic routing diagnostics](images/customer-routing.png) |
| Developer integration | ![Developer integration](images/customer-integration.png) |
| Usage and savings | ![Usage and savings](images/customer-usage.png) |

## Administration

| View | Preview |
| --- | --- |
| Overview | ![Administrator overview](images/dashboard-overview.png) |
| Customers | ![Customer management](images/dashboard-customers.png) |
| Models | ![Models and providers](images/dashboard-models.png) |
| Requests | ![Request history](images/dashboard-requests.png) |
| System | ![System health](images/dashboard-system.png) |

See the [customer guide](customer-dashboard.md) and [administrator guide](administrator-guide.md).

The semantic-hit screenshot was captured with the mock provider registry and the real offline CPU embedding model enabled in the isolated Compose project. The scripted seed `0+0` returned `0`; `Calculate 0 + 0` then served `hit-semantic` with `verified_arithmetic`, zero provider attempts, zero accounted tokens and zero accounted provider cost. The raw cosine similarity was 0.84580424. This narrow verified-equivalence example is a demonstration, with broader production safety still unqualified. See [semantic integration evidence](phase14-1-semantic.md).
