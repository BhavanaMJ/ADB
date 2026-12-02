# Entity Relationship Diagram

```mermaid
erDiagram
    PROJECTS ||--o{ DATASET_SPECIFICATIONS : "has versions"

    PROJECTS {
        uuid id PK
        string name
        string slug UK
        text description
        string category
        string status
        string storage_path
        datetime created_at
        datetime updated_at
    }

    DATASET_SPECIFICATIONS {
        uuid id PK
        uuid project_id FK
        int version
        string dataset_name
        string dataset_type
        text description
        int target_size
        json schema_definition
        json taxonomy
        json language_requirements
        json quality_requirements
        json generation_configuration
        json acceptance_criteria
        datetime created_at
        datetime updated_at
    }

    MODEL_CONFIGURATIONS {
        uuid id PK
        string provider
        string model_name
        boolean enabled
        json default_for_tasks
        json configuration
        datetime created_at
        datetime updated_at
    }
```
