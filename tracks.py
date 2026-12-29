"""Official preliminary briefs. Objectives are verbatim excerpts. Only explicit notes are considerations."""
SOURCE="https://devclubtrcac.in/hackcrypt/tracks"
VERIFIED="2026-12-29"
TRACKS={'PS-1': {'id': 'PS-01',
          'title': 'Intelligent Multi-Stage Cyberattack Detection and Automated Threat Correlation System',
          'description': 'Modern organizations operate across cloud infrastructure, endpoints, web '
                         'applications, databases, and identity management systems, generating enormous '
                         'volumes of security logs that make it hard to spot attacks spanning multiple '
                         'systems. Traditional monitoring tools detect individual suspicious activities but '
                         'fail to correlate low-level events into a full attack sequence. Build a '
                         'centralized platform that ingests and analyses heterogeneous security logs, '
                         'identifies suspicious behavioural patterns, correlates related events, and '
                         'reconstructs multi-stage attack scenarios — identifying attack paths, unusual '
                         'login patterns, privilege escalation, lateral movement, and prioritizing threats '
                         'by severity and risk.',
          'objectives': ['Build a centralized platform that ingests and analyses heterogeneous security '
                         'logs, identifies suspicious behavioural patterns, correlates related events, and '
                         'reconstructs multi-stage attack scenarios — identifying attack paths, unusual '
                         'login patterns, privilege escalation, lateral movement, and prioritizing threats '
                         'by severity and risk.'],
          'requirements': ['Multi-source log ingestion and normalization.',
                           'AI/ML-based anomaly detection.',
                           'Correlation of security events across different systems.',
                           'Attack-chain reconstruction and visualization.',
                           'Risk scoring and threat prioritization.',
                           'Real-time alerts with explainable detection results.',
                           'Automated defensive response recommendations.',
                           'Security dashboard with investigation history.'],
          'expected_outcomes': ['A working prototype that identifies and correlates suspicious activities '
                                'from simulated security logs and presents an understandable attack '
                                'timeline.'],
          'evaluation_considerations': []},
 'PS-2': {'id': 'PS-02',
          'title': 'Predictive Hospital Intelligence and Dynamic Resource Optimization System',
          'description': 'Hospitals frequently experience unpredictable patient inflow, bed shortages, '
                         'inefficient allocation of medical equipment, staff shortages, and delays, worsened '
                         'by fragmented systems for patient information, bed availability, medical '
                         'inventory, and staff schedules. Build an intelligent hospital management and '
                         'prediction platform integrating these data sources to forecast demand and '
                         'dynamically optimize resources — analysing historical admission patterns, current '
                         'occupancy, seasonal trends, emergency inflow, staffing availability, and medical '
                         'inventory to predict shortages before they occur.',
          'objectives': ['Build an intelligent hospital management and prediction platform integrating these '
                         'data sources to forecast demand and dynamically optimize resources — analysing '
                         'historical admission patterns, current occupancy, seasonal trends, emergency '
                         'inflow, staffing availability, and medical inventory to predict shortages before '
                         'they occur.'],
          'requirements': ['Predictive patient admission forecasting.',
                           'Real-time bed and facility availability tracking.',
                           'Intelligent staff and resource allocation.',
                           'Medical inventory and equipment shortage prediction.',
                           'Emergency demand forecasting.',
                           'Resource optimization algorithms.',
                           'Explainable recommendations for hospital administrators.',
                           'Privacy-conscious handling of patient information.'],
          'expected_outcomes': ['A prototype that predicts upcoming hospital resource requirements and '
                                'demonstrates how resources can be allocated more efficiently during normal '
                                'and high-demand situations.'],
          'evaluation_considerations': ['The system should support hospital operations, not independently '
                                        'diagnose patients or make clinical decisions.']},
 'PS-3': {'id': 'PS-03',
          'title': 'Autonomous Urban Traffic Intelligence and Emergency Mobility Optimization System',
          'description': 'Urban areas face increasingly complex traffic conditions due to unpredictable '
                         'vehicle movement, road closures, accidents, construction activities, and '
                         'fixed-timing signals that cannot respond dynamically. Build an intelligent traffic '
                         'management platform analysing real-time and historical traffic data to predict '
                         'congestion, detect incidents, optimize signal timings, and coordinate emergency '
                         'vehicle movement — considering multiple interconnected roads together rather than '
                         'optimizing a single intersection independently, and preventing congestion from '
                         'shifting to neighbouring areas.',
          'objectives': ['Build an intelligent traffic management platform analysing real-time and '
                         'historical traffic data to predict congestion, detect incidents, optimize signal '
                         'timings, and coordinate emergency vehicle movement — considering multiple '
                         'interconnected roads together rather than optimizing a single intersection '
                         'independently, and preventing congestion from shifting to neighbouring areas.'],
          'requirements': ['Real-time or simulated traffic data ingestion.',
                           'Traffic density and congestion prediction.',
                           'Accident and road-blockage detection.',
                           'Dynamic traffic signal optimization.',
                           'Emergency vehicle priority routing.',
                           'Multi-intersection traffic coordination.',
                           'Alternative route recommendations.',
                           'Interactive city traffic visualization.'],
          'expected_outcomes': ['A simulation-based prototype demonstrating how the system reduces '
                                'congestion and improves emergency vehicle movement under varying traffic '
                                'conditions.'],
          'evaluation_considerations': []},
 'PS-4': {'id': 'PS-04',
          'title': 'Hyperlocal Flood Prediction, Urban Waterlogging Detection and Disaster Response '
                   'Intelligence Platform',
          'description': 'Urban flooding and waterlogging are worsening due to unpredictable rainfall, '
                         'inadequate drainage infrastructure, rapid urbanization, and poor coordination '
                         'between disaster management authorities. Existing warning systems rely on broad '
                         'weather forecasts and fail to identify which specific streets or localities will '
                         'flood. Build an intelligent disaster prediction and response platform combining '
                         'rainfall data, geographical elevation, drainage infrastructure, historical flood '
                         'records, water-level sensors, and crowdsourced reports to predict localized '
                         'waterlogging risks, identify vulnerable areas, estimate flood severity, and '
                         'generate actionable response recommendations.',
          'objectives': ['Build an intelligent disaster prediction and response platform combining rainfall '
                         'data, geographical elevation, drainage infrastructure, historical flood records, '
                         'water-level sensors, and crowdsourced reports to predict localized waterlogging '
                         'risks, identify vulnerable areas, estimate flood severity, and generate actionable '
                         'response recommendations.'],
          'requirements': ['Rainfall and weather data integration.',
                           'Geospatial flood-risk mapping.',
                           'Hyperlocal waterlogging prediction.',
                           'Drainage capacity and water-level analysis.',
                           'Crowdsourced incident reporting and verification.',
                           'Risk classification and early-warning notifications.',
                           'Emergency route and resource recommendations.',
                           'Real-time interactive disaster management dashboard.'],
          'expected_outcomes': ['A working prototype that predicts flood-prone locations using sample or '
                                'simulated data and demonstrates localized alerts and emergency response '
                                'coordination.'],
          'evaluation_considerations': []},
 'PS-5': {'id': 'PS-05',
          'title': 'AI-Driven Smart Energy Grid, Demand Forecasting and Distributed Energy Optimization '
                   'System',
          'description': 'Modern electricity distribution networks face fluctuating demand, uneven '
                         'consumption patterns, power losses, renewable energy variability, and inefficient '
                         'load distribution. Traditional systems struggle to coordinate distributed '
                         'renewable energy sources, battery storage systems, and consumer demand together. '
                         'Build an intelligent energy optimization platform capable of forecasting '
                         'electricity demand, identifying abnormal consumption patterns, and dynamically '
                         'coordinating energy distribution across multiple connected locations — weighing '
                         'renewable generation, battery storage availability, peak consumption periods, and '
                         'grid constraints to recommend optimal distribution strategies.',
          'objectives': ['Build an intelligent energy optimization platform capable of forecasting '
                         'electricity demand, identifying abnormal consumption patterns, and dynamically '
                         'coordinating energy distribution across multiple connected locations — weighing '
                         'renewable generation, battery storage availability, peak consumption periods, and '
                         'grid constraints to recommend optimal distribution strategies.'],
          'requirements': ['Short-term electricity demand forecasting.',
                           'Renewable energy generation prediction.',
                           'Abnormal consumption and loss detection.',
                           'Battery storage optimization.',
                           'Dynamic load balancing.',
                           'Peak demand management.',
                           'Energy distribution recommendations.',
                           'Simulation dashboard with energy analytics.'],
          'expected_outcomes': ['A simulation-based prototype that predicts energy requirements and '
                                'demonstrates optimized distribution while minimizing unnecessary energy '
                                'losses and peak-load pressure.'],
          'evaluation_considerations': []}}
