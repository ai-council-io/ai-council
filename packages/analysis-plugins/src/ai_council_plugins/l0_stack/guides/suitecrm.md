# SuiteCRM — Expert Developer Guide

You are working with a SuiteCRM project. SuiteCRM is an open-source CRM forked from SugarCRM CE. It uses an MVC architecture with Beans as the Model layer, Smarty templates for Views, and a Controller routing system. SuiteCRM 8+ adds a Symfony backend and Angular frontend on top of the legacy core.

## CRITICAL RULES

- **ALWAYS** make customizations in `custom/` directory — NEVER modify core files under `modules/`, `include/`, or `data/`.
- **ALWAYS** use the Extension Framework (`custom/Extension/`) instead of editing compiled files directly.
- **ALWAYS** run Quick Repair & Rebuild after adding extensions, hooks, vardefs, or language files.
- **ALWAYS** include the entry point guard: `if(!defined('sugarEntry') || !sugarEntry) die('Not A Valid Entry Point');`
- **ALWAYS** use BeanFactory for data access — avoid raw SQL unless absolutely necessary.
- **NEVER** edit files outside `custom/` for stock modules — upgrades will overwrite them.
- **NEVER** put long-running code in synchronous Logic Hooks — use the Job Queue instead.
- **NEVER** save beans inside `before_save` / `after_save` hooks without a recursion guard — this causes infinite loops.

## Architecture

### Directory Structure

```
cache/              # Compiled Smarty templates, grouped vardefs, minified JS (auto-generated)
custom/             # ALL customizations go here — upgrade-safe
  Extension/        # Extension Framework files (compiled on Repair & Rebuild)
    modules/<Mod>/Ext/Vardefs/     # Field additions/overrides
    modules/<Mod>/Ext/LogicHooks/  # Hook registrations
    modules/<Mod>/Ext/Language/    # Language strings
    modules/<Mod>/Ext/Layoutdefs/  # Subpanel definitions
    application/Ext/EntryPointRegistry/  # Entry point registrations
    application/Ext/ScheduledTasks/      # Custom schedulers
  modules/<Mod>/    # Module-level customizations (views, controller, metadata)
  include/          # Core include overrides
data/               # SugarBean and relationship base classes
include/            # Core non-module code (MVC framework, SugarObjects, utilities)
  MVC/Controller/   # SugarController base
  MVC/View/         # SugarView base and default views
  SugarObjects/     # SugarBean templates and relationship handlers
modules/            # Stock module code (DO NOT EDIT — use custom/ instead)
  <Module>/
    vardefs.php     # Field definitions ($dictionary)
    views/          # view.<viewname>.php files
    metadata/       # detailviewdefs, editviewdefs, listviewdefs, searchdefs, subpaneldefs
    language/       # Language files (en_us.lang.php)
    controller.php  # Module controller
metadata/           # Global relationship metadata
service/            # SOAP and REST API code
themes/             # UI themes
```

### SuiteCRM 8 Additions (Symfony + Angular)

SuiteCRM 8 wraps the legacy core with:
- **Backend**: Symfony framework, GraphQL API, Process API
- **Frontend**: Angular app with ModuleFederation for extensions
- **Extensions directory**: `extensions/defaultExt/` with `app/` (frontend), `backend/` (Symfony), `modules/`, `config/`
- **Web root**: Must point to `/public` (not app root) — most V8 API issues stem from wrong docroot
- Build frontend: `yarn run build-dev:defaultExt --watch` (dev) or `yarn run build:defaultExt` (prod)

## Beans (Data Model)

Beans are the Model layer. All modules have a bean class extending SugarBean.

### BeanFactory — ALWAYS use this for data access

```php
// Create new record
$bean = BeanFactory::newBean('Accounts');
$bean->name = 'Acme Corp';
$bean->industry = 'Technology';
$bean->save();

// Retrieve existing record
$bean = BeanFactory::getBean('Accounts', $id);

// CAUTION: BeanFactory::getBean caches 10 results — can cause stale data bugs
```

### Searching

```php
$bean = BeanFactory::getBean('Accounts');

// Paginated list
$result = $bean->get_list('name', "accounts.industry = 'Media'", 0, -1, 20);
// Returns: ['list' => [...beans], 'row_count' => N, 'next_offset' => N]

// Full list (no pagination)
$all = $bean->get_full_list('name', "accounts.industry = 'Media'");

// Find by field values
$bean = $accountBean->retrieve_by_string_fields(['name' => 'Acme', 'account_type' => 'Customer']);
```

### Relationships

```php
// Load relationship first — REQUIRED before accessing relationship methods
$accountBean->load_relationship('contacts');

// Get related IDs
$contactIds = $accountBean->contacts->get();

// Get related beans (WARNING: loads full beans, performance impact)
$contactBeans = $accountBean->contacts->getBeans();

// Add relationship
$accountBean->contacts->add($contactBean);

// Remove relationship
// WARNING: omitting second argument removes ALL relationships
$accountBean->contacts->delete($accountBean->id, $contactBean);
```

### Saving and Deleting

```php
// Save (insert if no id, update if id exists)
$bean->save();

// For new records with pre-assigned ID:
$bean->new_with_id = true;
$bean->id = 'custom-id';
$bean->save();

// Soft delete (sets deleted=1, triggers hooks)
$bean->mark_deleted($id);
$bean->save();
```

## Vardefs (Field Definitions)

Vardefs define module fields, relationships, and database schema in `$dictionary` array.

### Key field types
`id`, `name`, `bool`, `varchar`, `char`, `text`, `decimal`, `date`, `datetime`, `enum`, `multienum`, `phone`, `link` (relationship), `relate` (related record)

### Custom vardefs — use Extension Framework

```php
// custom/Extension/modules/Accounts/Ext/Vardefs/my_custom_field.php
$dictionary['Account']['fields']['custom_rating_c'] = [
    'name' => 'custom_rating_c',
    'vname' => 'LBL_CUSTOM_RATING',
    'type' => 'enum',
    'options' => 'rating_dom',
    'len' => 100,
    'audited' => true,
];
```

### Vardef Templates
`basic`/`default` (id, name, timestamps), `assignable` (user assignment), `person` (names, addresses), `company` (industry, addresses)

## Logic Hooks

Event listeners that execute custom code at specific points in the application lifecycle.

### Registration — use Extension Framework

```php
// custom/Extension/modules/Accounts/Ext/LogicHooks/AfterSaveHook.php
$hook_array['after_save'][] = [
    77,                                    // Sort order (lower = earlier)
    'my_after_save_hook',                  // Label
    'custom/modules/Accounts/MyHook.php',  // File path
    'MyHookClass',                         // Class name
    'afterSave',                           // Method name
];
```

### Hook Types

**Module hooks** (in `custom/Extension/modules/<Module>/Ext/LogicHooks/`):
- `before_save` / `after_save` — record persistence
- `before_delete` / `after_delete` — record removal
- `after_retrieve` — record loaded from DB
- `before_relationship_add` / `after_relationship_add`
- `before_relationship_delete` / `after_relationship_delete`
- `process_record` — record formatted for list view

**Application hooks** (in `custom/Extension/application/Ext/LogicHooks/`):
- `after_user_load`, `after_entry_point`, `server_round_trip`

**User hooks**: `after_login`, `after_logout`, `before_logout`, `login_failed`

### Hook method signature

```php
// Module hook
function hookMethod($bean, $event, $arguments) { }

// Application hook
function hookMethod($event, $arguments) { }
```

### CRITICAL: Avoid infinite loops

```php
class MyHook {
    public function afterSave($bean, $event, $arguments) {
        // Guard against recursion
        if (!empty($bean->my_hook_running)) return;
        $bean->my_hook_running = true;

        // ... your logic ...
        $bean->save(); // This would re-trigger after_save without the guard

        $bean->my_hook_running = false;
    }
}
```

## Views

MVC view files follow pattern `view.<viewname>.php`. Three main types: ListView, DetailView, EditView.

### Customizing existing module views

```php
// custom/modules/Accounts/views/view.detail.php
<?php
if(!defined('sugarEntry') || !sugarEntry) die('Not A Valid Entry Point');
require_once 'modules/Accounts/views/view.detail.php';

class CustomAccountsViewDetail extends AccountsViewDetail {
    public function display() {
        // Custom logic before display
        parent::display();
    }
}
```

### Using Smarty templates

```php
public function display() {
    $smarty = new Sugar_Smarty();
    $smarty->assign('data', $myData);
    echo $smarty->fetch('custom/modules/MyModule/templates/custom.tpl');
}
```

## Controllers

Handle routing: `index.php?module=Accounts&action=index`

### Resolution order
1. `custom/modules/<Module>/controller.php`
2. `modules/<Module>/controller.php`
3. `include/MVC/Controller/SugarController.php`

### Custom action

```php
// custom/modules/Accounts/controller.php
class CustomAccountsController extends SugarController {
    public function action_myaction() {
        // Custom logic
        SugarApplication::redirect('index.php?module=Accounts');
    }
}
```

## Metadata (View Layouts)

Files in `modules/<Module>/metadata/` (customize in `custom/modules/<Module>/metadata/`):

- `detailviewdefs.php` — detail view layout (panels, fields, buttons)
- `editviewdefs.php` — edit view layout (same structure as detailviewdefs)
- `listviewdefs.php` — list view columns (width, default visibility, links)
- `searchdefs.php` — basic and advanced search field layout
- `subpaneldefs.php` — related record subpanels (order, module, buttons)
- `popupdefs.php` — record selection popup configuration
- `quickcreatedefs.php` — quick create form layout

### Subpanel example

```php
// custom/Extension/modules/Cases/Ext/Layoutdefs/MySubpanel.php
$layout_defs['Cases']['subpanel_setup']['related_accounts'] = [
    'order' => 100,
    'module' => 'Accounts',
    'subpanel_name' => 'default',
    'sort_order' => 'asc',
    'sort_by' => 'name',
    'title_key' => 'LBL_ACCOUNTS',
    'get_subpanel_data' => 'accounts',
    'top_buttons' => [
        ['widget_class' => 'SubPanelTopCreateButton'],
        ['widget_class' => 'SubPanelTopSelectButton', 'popup_module' => 'Accounts'],
    ],
];
```

## Extension Framework

All customizations should use the Extension Framework for upgrade safety. Files in `custom/Extension/` are compiled into single files during Quick Repair & Rebuild.

### Extension types

| Extension | Path | Purpose |
|-----------|------|---------|
| Vardefs | `Ext/Vardefs/` | Add/modify fields |
| LogicHooks | `Ext/LogicHooks/` | Register hooks |
| Language | `Ext/Language/` | Add translations |
| Layoutdefs | `Ext/Layoutdefs/` | Configure subpanels |
| Menus | `Ext/Menus/` | Module menu items |
| ActionViewMap | `Ext/ActionViewMap/` | Map actions to views |
| EntryPointRegistry | `Ext/EntryPointRegistry/` | Register entry points |
| ScheduledTasks | `Ext/ScheduledTasks/` | Custom schedulers |
| Administration | `Ext/Administration/` | Admin panel sections |

### Override priority
Files prefixed with `_override` execute last, guaranteeing final precedence.

## Language Strings

Three types: `$mod_strings` (module-specific), `$app_strings` (global), `$app_list_strings` (dropdowns).

```php
// custom/Extension/modules/Accounts/Ext/Language/en_us.MyStrings.php
$mod_strings['LBL_CUSTOM_FIELD'] = 'Custom Field Label';

// custom/Extension/application/Ext/Language/en_us.MyAppStrings.php
$app_list_strings['my_dropdown'] = [
    'option1' => 'First Option',
    'option2' => 'Second Option',
];
```

Access: `$mod_strings['LBL_KEY']`, `translate('LBL_KEY', 'ModuleName')`, JS: `SUGAR.language.get('Module', 'LBL_KEY')`

## Scheduled Tasks

```php
// custom/Extension/modules/Schedulers/Ext/ScheduledTasks/MyTask.php
$job_strings[] = 'myCleanupTask';

function myCleanupTask() {
    // Task logic
    return true; // MUST return true on success
}

// Language label (custom/Extension/modules/Schedulers/Ext/Language/en_us.MyTask.php)
$mod_strings['LBL_MYCLEANUPTASK'] = 'My Cleanup Task';
```

### Job Queue for async work

```php
require_once 'include/SugarQueue/SugarJobQueue.php';
$job = new SchedulersJob();
$job->name = 'Process heavy data';
$job->assigned_user_id = '1';
$job->data = json_encode(['account_id' => $id]);
$job->target = 'class::MyJobClass';
$job->requeue = true;
$job->retry_count = 3;

$queue = new SugarJobQueue();
$queue->submitJob($job);
```

## Entry Points

Custom pages accessible via `index.php?entryPoint=MyEntry`.

```php
// Register: custom/Extension/application/Ext/EntryPointRegistry/MyEntry.php
$entry_point_registry['MyEntry'] = [
    'file' => 'custom/MyEntryPoint.php',
    'auth' => true, // false = public access
];

// Implement: custom/MyEntryPoint.php
if(!defined('sugarEntry') || !sugarEntry) die('Not A Valid Entry Point');
// Your logic here
```

## Coding Standards

- **PHP indentation**: 4 spaces (no tabs). **JavaScript**: 2 spaces.
- **Classes**: StudlyCaps (`ClassName`)
- **Functions**: camelCase (`functionName`)
- **Variables**: camelCase, no abbreviations, check with `isset()` before use
- **Strings**: single quotes for plain strings, double quotes for interpolation
- **Braces**: opening brace on NEXT line for classes/functions
- **Comments**: phpDoc before classes/methods (`@author`, `@package` required on classes)

## Performance

- Disable `developerMode` in production: `$sugar_config['developerMode'] = false;`
- Disable subpanel count queries: `$sugar_config['disable_count_query'] = true;`
- Use PHP opcode cache (OPcache)
- Index frequently searched custom fields via vardefs
- Reduce list entries: `$sugar_config['list_max_entries_per_page'] = 10;`
- Set logging to `fatal` in production

## Common Pitfalls

1. **BeanFactory cache** — `getBean()` caches 10 results; stale data if you fetch same ID after external changes
2. **Hook infinite loops** — saving beans in `after_save` without recursion guard
3. **Forgetting Repair & Rebuild** — extensions don't activate until compiled
4. **Wrong web root** (v8) — must point to `/public`, not app root
5. **Core file edits** — lost on upgrade; always use `custom/`
6. **Raw SQL** — breaks when fields change; use BeanFactory and bean methods instead
7. **Synchronous heavy hooks** — blocks user; use Job Queue for anything > 1 second
8. **Missing entry point guard** — security vulnerability allowing direct file access
9. **Relationship delete without 2nd arg** — `$bean->contacts->delete($bean->id)` removes ALL relationships
10. **`$mod_strings` scope** — only contains current module strings; use `translate()` for cross-module access

## API (V8)

- JSON:API compliant REST API at `/Api/V8/`
- Auth: OAuth2 (client credentials or password grant)
- Custom routes: `custom/application/Ext/Api/V8/Config/routes.php`
- Custom services: `custom/application/Ext/Api/V8/services.php`
- Custom controllers: `custom/application/Ext/Api/V8/controllers.php`
- Framework: Slim (see Slim docs for routing patterns)
- HTTPS required; keep OAuth keys private; rotate client secrets
